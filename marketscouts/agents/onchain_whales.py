from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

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
from ..sources.onchain import (
    OnchainTransfer,
    classify_transfer_direction,
    filter_transfers,
    load_default_onchain_provider,
)
from .base import Agent
from .llm_refinement import apply_llm_result_to_payload, refine_signal_with_llm

DEFAULT_ONCHAIN_ASSET = "ONCHAIN_FLOW"


def run_onchain_whales(
    database_path: Path,
    api_key: str | None = None,
    dry_run: bool = False,
    transfers: Sequence[OnchainTransfer] | None = None,
    lookback_hours: int = 24,
    min_transfer_usd: float = 1_000_000,
    now: datetime | None = None,
    model_settings: Mapping[str, Any] | None = None,
    use_llm: bool = False,
) -> dict[str, Any]:
    started_at = now or utc_now()
    run_id = start_agent_run(database_path, "onchain-whales", started_at)

    try:
        provider = load_default_onchain_provider(api_key)
        if transfers is None:
            if provider is None:
                result = {
                    "agent": "onchain-whales",
                    "status": "skipped_no_api_key",
                    "run_id": run_id,
                    "started_at": format_datetime(started_at),
                    "transfer_count": 0,
                    "selected_signal": None,
                    "raw_event_count": 0,
                }
                finish_agent_run(
                    database_path, run_id, "completed", finished_at=started_at
                )
                return result
            transfers_to_process = provider.fetch_recent_transfers(
                lookback_hours=lookback_hours
            )
        else:
            transfers_to_process = list(transfers)

        filtered_transfers = filter_transfers(
            list(transfers_to_process), min_value_usd=min_transfer_usd
        )
        raw_event_rows: dict[str, int] = {}

        if not filtered_transfers:
            result = {
                "agent": "onchain-whales",
                "status": "no_signal",
                "run_id": run_id,
                "started_at": format_datetime(started_at),
                "transfer_count": len(transfers_to_process),
                "selected_signal": None,
                "raw_event_count": 0,
            }
            finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
            return result

        if not dry_run:
            for transfer in filtered_transfers:
                raw_event = _transfer_to_raw_event(transfer)
                raw_event_row_id = insert_raw_event(
                    database_path, raw_event, inserted_at=started_at
                )
                raw_event_rows[transfer.transaction_hash] = raw_event_row_id

        selected_signal: dict[str, Any] | None = None
        bias_direction, confidence, reason, strongest_transfer = _build_onchain_bias(
            filtered_transfers
        )

        if bias_direction is not None and strongest_transfer is not None:
            signal, signal_payload = _build_onchain_signal(
                direction=bias_direction,
                confidence=confidence,
                reason=reason,
                strongest_transfer=strongest_transfer,
                filtered_transfers=filtered_transfers,
                raw_event_rows=raw_event_rows,
                started_at=started_at,
            )
            signal, llm_metadata = refine_signal_with_llm(
                signal,
                _onchain_evidence(filtered_transfers),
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

        result = {
            "agent": "onchain-whales",
            "status": (
                "signal_written"
                if selected_signal is not None and not dry_run
                else ("dry_run" if dry_run else "no_signal")
            ),
            "run_id": run_id,
            "started_at": format_datetime(started_at),
            "transfer_count": len(transfers_to_process),
            "filtered_transfer_count": len(filtered_transfers),
            "selected_signal": selected_signal,
            "raw_event_count": len(raw_event_rows),
        }

        finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
        return result
    except Exception as exc:
        finish_agent_run(
            database_path, run_id, "failed", finished_at=started_at, error=str(exc)
        )
        raise


def print_onchain_whales_result(result: dict[str, Any], as_json: bool = False) -> None:
    if as_json:
        import json

        print(json.dumps(result, indent=2, sort_keys=True))
        return

    status = result["status"]
    if status == "skipped_no_api_key":
        print("On-chain scout skipped because no API key was configured.")
    elif status == "signal_written" and result.get("selected_signal"):
        signal = result["selected_signal"]
        print(
            f"On-chain whale signal created: {signal['direction']} {signal['asset']} ({signal['confidence']}/5)"
        )
        print(signal["reason"])
        print(
            "Evidence ids: "
            + ", ".join(str(evidence_id) for evidence_id in signal["evidence_ids"])
        )
    elif status == "dry_run" and result.get("selected_signal"):
        signal = result["selected_signal"]
        print(
            f"On-chain whale preview: {signal['direction']} {signal['asset']} ({signal['confidence']}/5)"
        )
        print(signal["reason"])
    else:
        print("No directional on-chain whale flow was produced.")


class OnchainWhalesScout(Agent):
    name = "onchain-whales"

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
        scout_config = self.config.scouts.get("onchain_whales", {})
        result = run_onchain_whales(
            database_path=self.config.database_path,
            api_key=self.config.onchain.get("api_key"),
            dry_run=self.dry_run,
            lookback_hours=int(scout_config.get("lookback_hours", 24)),
            min_transfer_usd=float(scout_config.get("min_transfer_usd", 1_000_000)),
            now=self.now,
            model_settings=self.config.model,
            use_llm=bool(scout_config.get("use_llm", False)),
        )
        print_onchain_whales_result(result, as_json=self.as_json)
        return 0


def _build_onchain_bias(
    transfers: Sequence[OnchainTransfer],
) -> tuple[Direction | None, int, str, OnchainTransfer | None]:
    if not transfers:
        return None, 0, "", None

    strongest_transfer = max(transfers, key=lambda transfer: transfer.amount_usd)
    weighted_score = 0.0
    bullish_total = 0.0
    bearish_total = 0.0

    for transfer in transfers:
        direction = classify_transfer_direction(transfer)
        if direction == Direction.bullish:
            weighted_score += transfer.amount_usd
            bullish_total += transfer.amount_usd
        elif direction == Direction.bearish:
            weighted_score -= transfer.amount_usd
            bearish_total += transfer.amount_usd

    if weighted_score > 0:
        direction = Direction.bullish
        bias_total = bullish_total
    elif weighted_score < 0:
        direction = Direction.bearish
        bias_total = bearish_total
    else:
        return None, 0, "", strongest_transfer

    confidence = _confidence_from_amount(bias_total, len(transfers))
    reason = (
        f"{len(transfers)} whale transfer(s) skew {direction.value.lower()} for {strongest_transfer.asset}. "
        f"Largest transfer was ${strongest_transfer.amount_usd:,.0f} via {strongest_transfer.transfer_type}."
    )
    return direction, confidence, reason, strongest_transfer


def _build_onchain_signal(
    *,
    direction: Direction,
    confidence: int,
    reason: str,
    strongest_transfer: OnchainTransfer,
    filtered_transfers: Sequence[OnchainTransfer],
    raw_event_rows: dict[str, int],
    started_at: datetime,
) -> tuple[Signal, dict[str, Any]]:
    asset = strongest_transfer.asset.strip().upper()
    evidence_ids = [
        str(raw_event_rows[transfer.transaction_hash])
        for transfer in filtered_transfers
        if transfer.transaction_hash in raw_event_rows
    ]
    signal = Signal(
        scout="onchain-whales",
        asset=asset,
        asset_class=AssetClass.crypto,
        direction=direction,
        confidence=confidence,
        reason=reason,
        evidence_ids=evidence_ids,
        created_at=started_at,
    )
    payload = {
        "asset": asset,
        "asset_class": AssetClass.crypto.value,
        "direction": direction.value,
        "confidence": confidence,
        "reason": reason,
        "evidence_ids": evidence_ids,
        "strongest_transfer": {
            "asset": strongest_transfer.asset,
            "amount_usd": strongest_transfer.amount_usd,
            "timestamp": format_datetime(strongest_transfer.timestamp),
            "transaction_hash": strongest_transfer.transaction_hash,
            "transfer_type": strongest_transfer.transfer_type,
            "from_entity": strongest_transfer.from_entity,
            "to_entity": strongest_transfer.to_entity,
        },
    }
    return signal, payload


def _onchain_evidence(transfers: Sequence[OnchainTransfer]) -> dict[str, Any]:
    return {
        "scout": "onchain-whales",
        "asset_class": AssetClass.crypto.value,
        "transfer_count": len(transfers),
        "transfers": [
            {
                "asset": transfer.asset,
                "amount_usd": transfer.amount_usd,
                "timestamp": format_datetime(transfer.timestamp),
                "transaction_hash": transfer.transaction_hash,
                "transfer_type": transfer.transfer_type,
                "from_entity": transfer.from_entity,
                "to_entity": transfer.to_entity,
                "direction": classify_transfer_direction(transfer).value,
            }
            for transfer in list(transfers)[:25]
        ],
    }


def _transfer_to_raw_event(transfer: OnchainTransfer) -> RawEvent:
    direction = classify_transfer_direction(transfer)
    return RawEvent(
        source="onchain",
        source_id=transfer.transaction_hash,
        asset=transfer.asset.strip().upper(),
        asset_class=AssetClass.crypto,
        event_type="onchain_transfer",
        occurred_at=transfer.timestamp,
        url=transfer.url,
        payload={
            "amount_usd": transfer.amount_usd,
            "transfer_type": transfer.transfer_type,
            "from_entity": transfer.from_entity,
            "to_entity": transfer.to_entity,
            "direction": direction.value,
        },
    )


def _confidence_from_amount(amount_usd: float, transfer_count: int) -> int:
    if amount_usd >= 50_000_000 or transfer_count >= 5:
        return 5
    if amount_usd >= 20_000_000 or transfer_count >= 4:
        return 4
    if amount_usd >= 5_000_000 or transfer_count >= 3:
        return 3
    return 2
