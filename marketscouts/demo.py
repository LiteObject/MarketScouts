from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from .db import (
    finish_agent_run,
    format_datetime,
    insert_raw_event,
    insert_signal,
    start_agent_run,
    utc_now,
)
from .models import AssetClass, Direction, RawEvent, Signal

DEMO_SEEDS = (
    (
        "insider-buys",
        "demo://insider-buys",
        3,
        "Demo insider buy aligns with the local portfolio drift signal.",
    ),
    (
        "institutional-holdings",
        "demo://institutional-holdings",
        4,
        "Demo institutional holdings move aligns with the local portfolio drift signal.",
    ),
)


def seed_demo_signals(
    database_path: Path,
    now: datetime | None = None,
    asset: str = "AAPL",
    asset_class: AssetClass = AssetClass.equity,
    direction: Direction = Direction.bullish,
) -> dict[str, Any]:
    started_at = now or utc_now()
    run_id = start_agent_run(database_path, "seed-demo-signals", started_at)

    try:
        seeded_signals: list[dict[str, Any]] = []

        for scout, url, confidence, reason in DEMO_SEEDS:
            raw_event = RawEvent(
                source=f"demo:{scout}",
                source_id=f"{scout}-{uuid4().hex}",
                asset=asset,
                asset_class=asset_class,
                event_type="demo_signal",
                occurred_at=started_at,
                url=url,
                payload={
                    "asset": asset,
                    "asset_class": asset_class.value,
                    "direction": direction.value,
                    "reason": reason,
                    "demo": True,
                },
            )
            raw_event_id = insert_raw_event(
                database_path, raw_event, inserted_at=started_at
            )
            signal = Signal(
                scout=scout,
                asset=asset,
                asset_class=asset_class,
                direction=direction,
                confidence=confidence,
                reason=reason,
                evidence_ids=[str(raw_event_id)],
                created_at=started_at,
            )
            signal_id = insert_signal(database_path, signal)

            seeded_signals.append(
                {
                    "scout": scout,
                    "signal_id": signal_id,
                    "raw_event_id": raw_event_id,
                    "reason": reason,
                    "confidence": confidence,
                }
            )

        finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
        return {
            "agent": "seed-demo-signals",
            "status": "seeded",
            "run_id": run_id,
            "started_at": format_datetime(started_at),
            "asset": asset,
            "asset_class": asset_class.value,
            "direction": direction.value,
            "seeded_signals": seeded_signals,
        }
    except Exception as exc:
        finish_agent_run(
            database_path, run_id, "failed", finished_at=started_at, error=str(exc)
        )
        raise
