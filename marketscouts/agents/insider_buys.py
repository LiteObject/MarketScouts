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
    Form4Filing,
    Form4Transaction,
    classify_form4_role,
    fetch_recent_form4_filings,
    group_form4_transactions,
    is_qualifying_form4_role,
    parse_form4_xml,
    pick_best_form4_group,
    role_seniority,
)
from .base import Agent
from .llm_refinement import apply_llm_result_to_payload, refine_signal_with_llm


def run_insider_buys(
    database_path: Path,
    min_buy_usd: float = 100_000,
    user_agent: str = "MarketScouts contact@example.com",
    lookback_days: int = 1,
    dry_run: bool = False,
    filings: Sequence[Form4Filing] | None = None,
    now: datetime | None = None,
    model_settings: Mapping[str, Any] | None = None,
    use_llm: bool = False,
) -> dict[str, Any]:
    started_at = now or utc_now()
    run_id = start_agent_run(database_path, "insider-buys", started_at)

    try:
        filings_to_process = (
            list(filings)
            if filings is not None
            else fetch_recent_form4_filings(
                user_agent=user_agent,
                lookback_days=lookback_days,
            )
        )

        parsed_transactions: list[Form4Transaction] = []
        raw_event_rows: dict[str, int] = {}
        skipped_filings: list[dict[str, Any]] = []

        for filing in filings_to_process:
            try:
                filing_transactions = parse_form4_xml(
                    filing.xml_text,
                    accession_number=filing.accession_number,
                    filing_url=filing.filing_url,
                    filed_at=filing.filed_at,
                    xml_url=filing.xml_url,
                )
            except ET.ParseError as exc:
                skipped_filings.append(
                    {
                        "accession_number": filing.accession_number,
                        "filing_url": filing.filing_url,
                        "xml_url": filing.xml_url,
                        "reason": "malformed_xml",
                        "error": str(exc),
                    }
                )
                continue

            parsed_transactions.extend(filing_transactions)

        if not dry_run:
            for transaction in parsed_transactions:
                raw_event = _transaction_to_raw_event(transaction)
                raw_event_row_id = insert_raw_event(
                    database_path, raw_event, inserted_at=started_at
                )
                raw_event_rows[transaction.transaction_id] = raw_event_row_id

        qualifying_transactions = [
            transaction
            for transaction in parsed_transactions
            if transaction.transaction_code == "P"
            and is_qualifying_form4_role(transaction.role)
            and transaction.transaction_value_usd >= min_buy_usd
        ]
        qualifying_groups = group_form4_transactions(qualifying_transactions)
        qualifying_group = pick_best_form4_group(parsed_transactions, min_buy_usd)
        selected_signal: dict[str, Any] | None = None

        if qualifying_group is not None:
            signal, signal_payload = _build_insider_signal(
                qualifying_group,
                raw_event_rows,
                started_at,
            )
            signal, llm_metadata = refine_signal_with_llm(
                signal,
                _insider_evidence(qualifying_group, signal.asset),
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
            "agent": "insider-buys",
            "status": (
                "signal_written"
                if selected_signal is not None and not dry_run
                else ("dry_run" if dry_run else "no_signal")
            ),
            "run_id": run_id,
            "started_at": format_datetime(started_at),
            "filing_count": len(filings_to_process),
            "transaction_count": len(parsed_transactions),
            "qualifying_group_count": len(qualifying_groups),
            "selected_signal": selected_signal,
            "raw_event_count": len(raw_event_rows),
            "skipped_filing_count": len(skipped_filings),
            "skipped_filings": skipped_filings,
        }

        finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
        return result
    except Exception as exc:
        finish_agent_run(
            database_path, run_id, "failed", finished_at=started_at, error=str(exc)
        )
        raise


def print_insider_buys_result(result: dict[str, Any], as_json: bool = False) -> None:
    if as_json:
        import json

        print(json.dumps(result, indent=2, sort_keys=True))
        return

    status = result["status"]
    skipped_filing_count = int(result.get("skipped_filing_count", 0))
    if status == "signal_written" and result.get("selected_signal"):
        signal = result["selected_signal"]
        print(
            f"Insider buy signal created: {signal['direction']} {signal['asset']} ({signal['confidence']}/5)"
        )
        print(signal["reason"])
        print(
            "Evidence ids: "
            + ", ".join(str(evidence_id) for evidence_id in signal["evidence_ids"])
        )
    elif status == "dry_run" and result.get("selected_signal"):
        signal = result["selected_signal"]
        print(
            f"Insider buy preview: {signal['direction']} {signal['asset']} ({signal['confidence']}/5)"
        )
        print(signal["reason"])
    else:
        print("No qualifying insider buy met the threshold.")

    if skipped_filing_count:
        print(f"Skipped {skipped_filing_count} malformed Form 4 filing(s).")


class InsiderBuyScout(Agent):
    name = "insider-buys"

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
        scout_config = self.config.scouts.get("insider_buys", {})
        result = run_insider_buys(
            database_path=self.config.database_path,
            min_buy_usd=float(scout_config.get("min_buy_usd", 100_000)),
            user_agent=str(
                self.config.sec.get("user_agent", "MarketScouts contact@example.com")
            ),
            dry_run=self.dry_run,
            now=self.now,
            model_settings=self.config.model,
            use_llm=bool(scout_config.get("use_llm", False)),
        )
        print_insider_buys_result(result, as_json=self.as_json)
        return 0


def _insider_evidence(group: Sequence[Form4Transaction], asset: str) -> dict[str, Any]:
    return {
        "scout": "insider-buys",
        "asset": asset,
        "asset_class": AssetClass.equity.value,
        "transactions": [
            {
                "insider_name": transaction.insider_name,
                "role": classify_form4_role(transaction.role),
                "transaction_code": transaction.transaction_code,
                "shares": transaction.shares,
                "price_per_share": transaction.price_per_share,
                "transaction_value_usd": transaction.transaction_value_usd,
                "transaction_date": format_datetime(transaction.transaction_date),
                "issuer_name": transaction.issuer_name,
                "ticker": transaction.ticker,
            }
            for transaction in group
        ],
    }


def _transaction_to_raw_event(transaction: Form4Transaction) -> RawEvent:
    return RawEvent(
        source="sec_form4",
        source_id=transaction.transaction_id,
        asset=(transaction.ticker or transaction.issuer_name).strip().upper(),
        asset_class=AssetClass.equity,
        event_type="form4_purchase",
        occurred_at=transaction.transaction_date,
        url=transaction.filing_url,
        payload={
            "accession_number": transaction.accession_number,
            "issuer_name": transaction.issuer_name,
            "ticker": transaction.ticker,
            "insider_name": transaction.insider_name,
            "role": transaction.role,
            "transaction_code": transaction.transaction_code,
            "shares": transaction.shares,
            "price_per_share": transaction.price_per_share,
            "transaction_value_usd": transaction.transaction_value_usd,
            "transaction_date": format_datetime(transaction.transaction_date),
            "xml_url": transaction.xml_url,
        },
    )


def _build_insider_signal(
    group: list[Form4Transaction],
    raw_event_rows: dict[str, int],
    started_at: datetime,
) -> tuple[Signal, dict[str, Any]]:
    best_transaction = max(
        group,
        key=lambda transaction: (
            transaction.transaction_value_usd,
            role_seniority(transaction.role),
            transaction.transaction_date,
        ),
    )
    asset = (best_transaction.ticker or best_transaction.issuer_name).strip().upper()
    evidence_ids = [
        str(raw_event_rows.get(transaction.transaction_id, transaction.transaction_id))
        for transaction in group
    ]
    reason = (
        f"{best_transaction.insider_name} ({classify_form4_role(best_transaction.role)}) "
        f"bought {best_transaction.shares:,.0f} shares of {asset} for about ${best_transaction.transaction_value_usd:,.0f}."
    )
    confidence = _confidence_for_insider_buy(
        best_transaction.transaction_value_usd, best_transaction.role
    )
    signal = Signal(
        scout="insider-buys",
        asset=asset,
        asset_class=AssetClass.equity,
        direction=Direction.bullish,
        confidence=confidence,
        reason=reason,
        evidence_ids=evidence_ids,
        created_at=started_at,
    )
    payload = {
        "asset": asset,
        "asset_class": AssetClass.equity.value,
        "direction": Direction.bullish.value,
        "confidence": confidence,
        "reason": reason,
        "evidence_ids": evidence_ids,
        "insider_name": best_transaction.insider_name,
        "role": classify_form4_role(best_transaction.role),
        "transaction_value_usd": best_transaction.transaction_value_usd,
        "transaction_date": format_datetime(best_transaction.transaction_date),
        "ticker": best_transaction.ticker,
        "issuer_name": best_transaction.issuer_name,
    }
    return signal, payload


def _confidence_for_insider_buy(value_usd: float, role: str) -> int:
    seniority = role_seniority(role)
    if value_usd >= 1_000_000 and seniority >= 5:
        return 5
    if value_usd >= 500_000 and seniority >= 4:
        return 4
    if value_usd >= 250_000 and seniority >= 3:
        return 3
    return 2 if value_usd >= 100_000 else 1
