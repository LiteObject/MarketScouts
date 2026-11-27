from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence
import xml.etree.ElementTree as ET

from ..config import RuntimeConfig
from ..db import (
    finish_agent_run,
    format_datetime,
    insert_raw_event,
    insert_signal,
    start_agent_run,
    utc_now,
)
from ..models import AssetClass, Direction, RawEvent, Signal
from ..sources.sec import (
    ThirteenFFiling,
    ThirteenFHoldingChange,
    compare_13f_holdings,
    fetch_recent_13f_filings,
    parse_13f_information_table,
    pick_best_13f_change,
)
from .base import Agent
from .llm_refinement import apply_llm_result_to_payload, refine_signal_with_llm

DEFAULT_FUND_WATCHLIST: list[tuple[str, str]] = [
    ("Berkshire Hathaway", "0001067983"),
    ("Bridgewater Associates", "0001350694"),
    ("Renaissance Technologies", "0001037389"),
    ("Citadel Advisors", "0001423053"),
    ("Two Sigma Investments", "0001179392"),
]


def run_institutional_holdings(  # pylint: disable=too-many-statements
    database_path: Path,
    min_change_usd: float = 50_000_000,
    user_agent: str = "MarketScouts contact@example.com",
    dry_run: bool = False,
    watchlist: Sequence[tuple[str, str]] | None = None,
    filings_by_cik: (
        Mapping[str, tuple[ThirteenFFiling | None, ThirteenFFiling | None]] | None
    ) = None,
    now: datetime | None = None,
    model_settings: Mapping[str, Any] | None = None,
    use_llm: bool = False,
) -> dict[str, Any]:
    started_at = now or utc_now()
    run_id = start_agent_run(database_path, "institutional-holdings", started_at)

    try:
        active_watchlist = (
            list(watchlist) if watchlist is not None else list(DEFAULT_FUND_WATCHLIST)
        )
        all_changes: list[ThirteenFHoldingChange] = []
        raw_event_rows: dict[tuple[str, str], int] = {}
        per_fund: list[dict[str, Any]] = []
        skipped_funds: list[dict[str, Any]] = []

        for fund_name, cik in active_watchlist:
            current_filing: ThirteenFFiling | None = None
            previous_filing: ThirteenFFiling | None = None

            if filings_by_cik and cik in filings_by_cik:
                current_filing, previous_filing = filings_by_cik[cik]
            else:
                filings = fetch_recent_13f_filings(
                    cik=cik, user_agent=user_agent, fund_name=fund_name
                )
                current_filing = filings[0] if len(filings) >= 1 else None
                previous_filing = filings[1] if len(filings) >= 2 else None

            if current_filing is None or previous_filing is None:
                per_fund.append(
                    {
                        "fund_name": fund_name,
                        "cik": cik,
                        "status": "insufficient_filings",
                    }
                )
                continue

            try:
                current_holdings = parse_13f_information_table(
                    current_filing.xml_text,
                    fund_name=current_filing.fund_name,
                    cik=current_filing.cik,
                    accession_number=current_filing.accession_number,
                    filing_url=current_filing.filing_url,
                    filed_at=current_filing.filed_at,
                    xml_url=current_filing.xml_url,
                )
            except ET.ParseError as exc:
                skipped_funds.append(
                    {
                        "fund_name": fund_name,
                        "cik": cik,
                        "which": "current",
                        "accession_number": current_filing.accession_number,
                        "filing_url": current_filing.filing_url,
                        "xml_url": current_filing.xml_url,
                        "reason": "malformed_xml",
                        "error": str(exc),
                    }
                )
                per_fund.append(
                    {
                        "fund_name": fund_name,
                        "cik": cik,
                        "status": "malformed_filing",
                        "which": "current",
                        "error": str(exc),
                    }
                )
                continue

            try:
                previous_holdings = parse_13f_information_table(
                    previous_filing.xml_text,
                    fund_name=previous_filing.fund_name,
                    cik=previous_filing.cik,
                    accession_number=previous_filing.accession_number,
                    filing_url=previous_filing.filing_url,
                    filed_at=previous_filing.filed_at,
                    xml_url=previous_filing.xml_url,
                )
            except ET.ParseError as exc:
                skipped_funds.append(
                    {
                        "fund_name": fund_name,
                        "cik": cik,
                        "which": "previous",
                        "accession_number": previous_filing.accession_number,
                        "filing_url": previous_filing.filing_url,
                        "xml_url": previous_filing.xml_url,
                        "reason": "malformed_xml",
                        "error": str(exc),
                    }
                )
                per_fund.append(
                    {
                        "fund_name": fund_name,
                        "cik": cik,
                        "status": "malformed_filing",
                        "which": "previous",
                        "error": str(exc),
                    }
                )
                continue

            fund_changes = compare_13f_holdings(current_holdings, previous_holdings)
            all_changes.extend(fund_changes)

            if not dry_run:
                for change in fund_changes:
                    raw_event = _holding_change_to_raw_event(change)
                    raw_event_row_id = insert_raw_event(
                        database_path, raw_event, inserted_at=started_at
                    )
                    raw_event_rows[(change.fund_name, change.asset)] = raw_event_row_id

            selected_change = pick_best_13f_change(fund_changes, min_change_usd)
            per_fund.append(
                {
                    "fund_name": fund_name,
                    "cik": cik,
                    "status": "parsed",
                    "change_count": len(fund_changes),
                    "selected_change": (
                        _serialize_change(selected_change) if selected_change else None
                    ),
                }
            )

        best_change = pick_best_13f_change(all_changes, min_change_usd)
        selected_signal: dict[str, Any] | None = None

        if best_change is not None:
            signal, signal_payload = _build_holdings_signal(
                best_change, raw_event_rows, started_at
            )
            signal, llm_metadata = refine_signal_with_llm(
                signal,
                _holdings_evidence(best_change, signal.asset),
                enabled=use_llm,
                model_settings=model_settings,
            )
            signal_payload = apply_llm_result_to_payload(
                signal_payload, signal, llm_metadata
            )
            if not dry_run:
                signal_id = insert_signal(database_path, signal)
                selected_signal = {**signal_payload, "id": signal_id}
            else:
                selected_signal = {**signal_payload, "id": None}

        result: dict[str, Any] = {
            "agent": "institutional-holdings",
            "status": (
                "signal_written"
                if selected_signal is not None and not dry_run
                else ("dry_run" if dry_run else "no_signal")
            ),
            "run_id": run_id,
            "started_at": format_datetime(started_at),
            "fund_count": len(active_watchlist),
            "change_count": len(all_changes),
            "per_fund": per_fund,
            "selected_signal": selected_signal,
            "raw_event_count": len(raw_event_rows),
            "skipped_fund_count": len(skipped_funds),
            "skipped_funds": skipped_funds,
        }

        finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
        return result
    except Exception as exc:
        finish_agent_run(
            database_path, run_id, "failed", finished_at=started_at, error=str(exc)
        )
        raise


def print_institutional_holdings_result(
    result: dict[str, Any], as_json: bool = False
) -> None:
    if as_json:
        import json

        print(json.dumps(result, indent=2, sort_keys=True))
        return

    status = result["status"]
    skipped_fund_count = int(result.get("skipped_fund_count", 0))
    if status == "signal_written" and result.get("selected_signal"):
        signal = result["selected_signal"]
        print(
            f"Institutional holdings signal created: {signal['direction']} {signal['asset']} ({signal['confidence']}/5)"
        )
        print(signal["reason"])
        print(
            "Evidence ids: "
            + ", ".join(str(evidence_id) for evidence_id in signal["evidence_ids"])
        )
    elif status == "dry_run" and result.get("selected_signal"):
        signal = result["selected_signal"]
        print(
            f"Institutional holdings preview: {signal['direction']} {signal['asset']} ({signal['confidence']}/5)"
        )
        print(signal["reason"])
    else:
        print("No institutional holding change met the threshold.")

    if skipped_fund_count:
        print(f"Skipped {skipped_fund_count} malformed 13F filing pair(s).")


class InstitutionalHoldingsScout(Agent):
    name = "institutional-holdings"

    def __init__(
        self,
        config: RuntimeConfig,
        dry_run: bool = False,
        as_json: bool = False,
        now: datetime | None = None,
    ) -> None:
        self.config = config
        self.dry_run = dry_run
        self.as_json = as_json
        self.now = now

    def run(self) -> int:
        scout_config = self.config.scouts.get("institutional_holdings", {})
        result = run_institutional_holdings(
            database_path=self.config.database_path,
            min_change_usd=float(scout_config.get("min_change_usd", 50_000_000)),
            user_agent=str(
                self.config.sec.get("user_agent", "MarketScouts contact@example.com")
            ),
            dry_run=self.dry_run,
            now=self.now,
            model_settings=self.config.model,
            use_llm=bool(scout_config.get("use_llm", False)),
        )
        print_institutional_holdings_result(result, as_json=self.as_json)
        return 0


def _holdings_evidence(change: ThirteenFHoldingChange, asset: str) -> dict[str, Any]:
    return {
        "scout": "institutional-holdings",
        "asset": asset,
        "asset_class": AssetClass.equity.value,
        "fund_name": change.fund_name,
        "cik": change.cik,
        "cusip": change.cusip,
        "change_type": change.change_type,
        "current_value_usd": change.current_value_usd,
        "previous_value_usd": change.previous_value_usd,
        "delta_usd": change.delta_usd,
    }


def _serialize_change(change: ThirteenFHoldingChange | None) -> dict[str, Any] | None:
    if change is None:
        return None
    return {
        "fund_name": change.fund_name,
        "cik": change.cik,
        "asset": change.asset,
        "cusip": change.cusip,
        "change_type": change.change_type,
        "current_value_usd": change.current_value_usd,
        "previous_value_usd": change.previous_value_usd,
        "delta_usd": change.delta_usd,
        "direction": _direction_for_change_type(change.change_type).value,
        "confidence": _confidence_for_change(change),
    }


def _direction_for_change_type(change_type: str) -> Direction:
    if change_type in {"NEW_POSITION", "INCREASED"}:
        return Direction.bullish
    return Direction.bearish


def _confidence_for_change(change: ThirteenFHoldingChange) -> int:
    size = max(
        abs(change.delta_usd), change.current_value_usd, change.previous_value_usd
    )
    if size >= 1_000_000_000:
        return 5
    if size >= 500_000_000:
        return 4
    if size >= 100_000_000:
        return 3
    return 2


def _holding_change_to_raw_event(change: ThirteenFHoldingChange) -> RawEvent:
    direction = _direction_for_change_type(change.change_type)
    return RawEvent(
        source="sec_13f",
        source_id=f"{change.cik}:{change.asset}:{change.change_type}",
        asset=change.asset.strip().upper(),
        asset_class=AssetClass.equity,
        event_type="13f_holding_change",
        occurred_at=_filing_time(change),
        url=(
            change.current_filing.filing_url
            if change.current_filing
            else change.previous_filing.filing_url
        ),
        payload={
            "fund_name": change.fund_name,
            "cik": change.cik,
            "asset": change.asset,
            "cusip": change.cusip,
            "change_type": change.change_type,
            "direction": direction.value,
            "current_value_usd": change.current_value_usd,
            "previous_value_usd": change.previous_value_usd,
            "delta_usd": change.delta_usd,
            "current_accession_number": (
                change.current_filing.accession_number
                if change.current_filing
                else None
            ),
            "previous_accession_number": (
                change.previous_filing.accession_number
                if change.previous_filing
                else None
            ),
        },
    )


def _build_holdings_signal(
    change: ThirteenFHoldingChange,
    raw_event_rows: dict[tuple[str, str], int],
    started_at: datetime,
) -> tuple[Signal, dict[str, Any]]:
    direction = _direction_for_change_type(change.change_type)
    evidence_id = raw_event_rows.get((change.fund_name, change.asset))
    evidence_ids = [str(evidence_id)] if evidence_id is not None else [change.asset]
    reason = (
        f"{change.fund_name} {change.change_type.lower().replace('_', ' ')} {change.asset} "
        f"by ${abs(change.delta_usd):,.0f}."
    )
    confidence = _confidence_for_change(change)
    signal = Signal(
        scout="institutional-holdings",
        asset=change.asset.strip().upper(),
        asset_class=AssetClass.equity,
        direction=direction,
        confidence=confidence,
        reason=reason,
        evidence_ids=evidence_ids,
        created_at=started_at,
    )
    payload = {
        "asset": change.asset.strip().upper(),
        "asset_class": AssetClass.equity.value,
        "direction": direction.value,
        "confidence": confidence,
        "reason": reason,
        "evidence_ids": evidence_ids,
        "fund_name": change.fund_name,
        "cik": change.cik,
        "change_type": change.change_type,
        "current_value_usd": change.current_value_usd,
        "previous_value_usd": change.previous_value_usd,
        "delta_usd": change.delta_usd,
    }
    return signal, payload


def _filing_time(change: ThirteenFHoldingChange) -> datetime:
    if change.current_filing is not None:
        return change.current_filing.filed_at
    if change.previous_filing is not None:
        return change.previous_filing.filed_at
    return utc_now()
