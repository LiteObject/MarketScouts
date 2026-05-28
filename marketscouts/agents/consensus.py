from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..config import RuntimeConfig
from ..db import (
    finish_agent_run,
    format_datetime,
    has_recent_consensus,
    insert_consensus,
    read_recent_signals,
    start_agent_run,
    utc_now,
)
from ..models import AssetClass, ConsensusEvent, Direction, StoredSignal
from .base import Agent


def _signal_sort_key(signal: StoredSignal) -> tuple[datetime, int]:
    return signal.created_at, signal.id


def _group_latest_signals_by_scout(
    signals: list[StoredSignal],
) -> dict[tuple[str, AssetClass, Direction], dict[str, StoredSignal]]:
    groups: dict[tuple[str, AssetClass, Direction], dict[str, StoredSignal]] = (
        defaultdict(dict)
    )

    for signal in signals:
        if signal.direction == Direction.neutral:
            continue

        key = (signal.asset, signal.asset_class, signal.direction)
        existing = groups[key].get(signal.scout)
        if existing is None or _signal_sort_key(signal) > _signal_sort_key(existing):
            groups[key][signal.scout] = signal

    return groups


def serialize_consensus_record(
    consensus_id: int | None, consensus: ConsensusEvent
) -> dict[str, Any]:
    return {
        "id": consensus_id,
        "asset": consensus.asset,
        "asset_class": consensus.asset_class.value,
        "direction": consensus.direction.value,
        "scout_names": list(consensus.scout_names),
        "signal_ids": list(consensus.signal_ids),
        "reasons": list(consensus.reasons),
        "created_at": format_datetime(consensus.created_at),
    }


def run_consensus(
    database_path: Path,
    min_agree: int = 3,
    window_days: int = 7,
    cooldown_hours: int = 72,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    started_at = now or utc_now()
    run_id = start_agent_run(database_path, "consensus", started_at)

    try:
        recent_signals = read_recent_signals(
            database_path, days=window_days, now=started_at
        )
        grouped_signals = _group_latest_signals_by_scout(recent_signals)
        created_consensus: list[dict[str, Any]] = []
        skipped_groups: list[dict[str, Any]] = []

        for key in sorted(
            grouped_signals.keys(),
            key=lambda item: (item[0], item[1].value, item[2].value),
        ):
            asset, asset_class, direction = key
            scout_map = grouped_signals[key]

            if len(scout_map) < min_agree:
                skipped_groups.append(
                    {
                        "asset": asset,
                        "asset_class": asset_class.value,
                        "direction": direction.value,
                        "reason": "insufficient_distinct_scouts",
                        "scout_count": len(scout_map),
                    }
                )
                continue

            if has_recent_consensus(
                database_path,
                asset=asset,
                asset_class=asset_class,
                direction=direction,
                since=started_at - timedelta(hours=cooldown_hours),
            ):
                skipped_groups.append(
                    {
                        "asset": asset,
                        "asset_class": asset_class.value,
                        "direction": direction.value,
                        "reason": "cooldown_active",
                        "scout_count": len(scout_map),
                    }
                )
                continue

            ordered_signals = sorted(scout_map.values(), key=_signal_sort_key)
            consensus = ConsensusEvent(
                asset=asset,
                asset_class=asset_class,
                direction=direction,
                scout_names=[signal.scout for signal in ordered_signals],
                signal_ids=[signal.id for signal in ordered_signals],
                reasons=[signal.reason for signal in ordered_signals],
                created_at=started_at,
            )

            if dry_run:
                created_consensus.append(
                    {
                        "preview": True,
                        "asset": consensus.asset,
                        "asset_class": consensus.asset_class.value,
                        "direction": consensus.direction.value,
                        "scout_names": list(consensus.scout_names),
                        "signal_ids": list(consensus.signal_ids),
                        "reasons": list(consensus.reasons),
                    }
                )
                continue

            consensus_id = insert_consensus(database_path, consensus)
            created_consensus.append(
                serialize_consensus_record(consensus_id, consensus)
            )

        result: dict[str, Any] = {
            "agent": "consensus",
            "status": (
                "dry_run"
                if dry_run
                else ("consensus_created" if created_consensus else "no_consensus")
            ),
            "run_id": run_id,
            "started_at": format_datetime(started_at),
            "window_days": window_days,
            "cooldown_hours": cooldown_hours,
            "min_agree": min_agree,
            "signal_count": len(recent_signals),
            "group_count": len(grouped_signals),
            "created_count": len(created_consensus),
            "created_consensus": created_consensus,
            "skipped_groups": skipped_groups,
        }

        finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
        return result
    except Exception as exc:
        finish_agent_run(
            database_path, run_id, "failed", finished_at=started_at, error=str(exc)
        )
        raise


def print_consensus_result(result: dict[str, Any], as_json: bool = False) -> None:
    if as_json:
        import json

        print(json.dumps(result, indent=2, sort_keys=True))
        return

    status = result["status"]
    if status == "dry_run":
        print(
            f"Consensus preview: {result['created_count']} group(s) would be created."
        )
    elif status == "consensus_created":
        print(f"Consensus created: {result['created_count']} group(s)")
    else:
        print("No consensus met the threshold or cooldown rules.")

    for consensus in result.get("created_consensus", []):
        print(
            f"- {consensus['direction']} {consensus['asset']} from {', '.join(consensus['scout_names'])}"
        )


class ConsensusEngine(Agent):
    name = "consensus"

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
        result = run_consensus(
            database_path=self.config.database_path,
            min_agree=int(self.config.consensus.get("min_agree", 3)),
            window_days=int(self.config.consensus.get("window_days", 7)),
            cooldown_hours=int(self.config.consensus.get("cooldown_hours", 72)),
            dry_run=self.dry_run,
            now=self.now,
        )
        print_consensus_result(result, as_json=self.as_json)
        return 0
