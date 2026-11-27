from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Sequence

from .models import (
    AssetClass,
    ConsensusEvent,
    DispatchAttempt,
    Direction,
    RawEvent,
    Signal,
    StoredConsensusEvent,
    StoredRawEvent,
    StoredSignal,
)

EXPECTED_TABLES = {
    "agent_runs",
    "raw_events",
    "signals",
    "consensus",
    "dispatch_log",
}


SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS raw_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    asset TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    event_type TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    url TEXT,
    payload_json TEXT NOT NULL,
    inserted_at TEXT NOT NULL,
    UNIQUE(source, source_id)
);

CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scout TEXT NOT NULL,
    asset TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    direction TEXT NOT NULL,
    confidence INTEGER NOT NULL,
    reason TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS consensus (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    direction TEXT NOT NULL,
    scouts_json TEXT NOT NULL,
    signal_ids_json TEXT NOT NULL,
    reasons_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    dispatched INTEGER NOT NULL DEFAULT 0,
    UNIQUE(asset, direction, scouts_json, created_at)
);

CREATE TABLE IF NOT EXISTS dispatch_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    consensus_id INTEGER NOT NULL,
    channel TEXT NOT NULL,
    status TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    error TEXT,
    FOREIGN KEY(consensus_id) REFERENCES consensus(id)
);
"""


def init_db(database_path: Path) -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database_path) as connection:
        connection.executescript(SCHEMA)


def table_names(database_path: Path) -> set[str]:
    if not database_path.exists():
        return set()

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    return {row[0] for row in rows}


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def format_datetime(value: datetime | None = None) -> str:
    moment = value or utc_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    else:
        moment = moment.astimezone(timezone.utc)
    return moment.replace(microsecond=0).isoformat()


def parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)


def connect(database_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def insert_raw_event(
    database_path: Path, raw_event: RawEvent, inserted_at: datetime | None = None
) -> int:
    with connect(database_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO raw_events (
                source, source_id, asset, asset_class, event_type,
                occurred_at, url, payload_json, inserted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, source_id) DO UPDATE SET
                asset = excluded.asset,
                asset_class = excluded.asset_class,
                event_type = excluded.event_type,
                occurred_at = excluded.occurred_at,
                url = excluded.url,
                payload_json = excluded.payload_json
            RETURNING id
            """,
            (
                raw_event.source,
                raw_event.source_id,
                raw_event.asset,
                raw_event.asset_class.value,
                raw_event.event_type,
                format_datetime(raw_event.occurred_at),
                raw_event.url,
                json.dumps(raw_event.payload, sort_keys=True),
                format_datetime(inserted_at),
            ),
        )
        row = cursor.fetchone()
        return int(row["id"])


def insert_signal(database_path: Path, signal: Signal) -> int:
    with connect(database_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO signals (
                scout, asset, asset_class, direction, confidence,
                reason, evidence_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                signal.scout,
                signal.asset,
                signal.asset_class.value,
                signal.direction.value,
                signal.confidence,
                signal.reason,
                json.dumps(signal.evidence_ids, sort_keys=True),
                format_datetime(signal.created_at),
            ),
        )
        return int(cursor.lastrowid)


def read_signals_since(database_path: Path, since: datetime) -> list[StoredSignal]:
    with connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT * FROM signals
            WHERE created_at >= ?
            ORDER BY created_at ASC, id ASC
            """,
            (format_datetime(since),),
        ).fetchall()
    return [_signal_from_row(row) for row in rows]


def read_recent_signals(
    database_path: Path, days: int, now: datetime | None = None
) -> list[StoredSignal]:
    current_time = now or utc_now()
    return read_signals_since(database_path, current_time - timedelta(days=days))


def read_signals_by_ids(
    database_path: Path, signal_ids: Sequence[int]
) -> list[StoredSignal]:
    if not signal_ids:
        return []

    placeholders = ", ".join("?" for _ in signal_ids)
    with connect(database_path) as connection:
        rows = connection.execute(
            f"SELECT * FROM signals WHERE id IN ({placeholders}) ORDER BY created_at ASC, id ASC",
            tuple(signal_ids),
        ).fetchall()
    return [_signal_from_row(row) for row in rows]


def insert_consensus(
    database_path: Path, consensus: ConsensusEvent, dispatched: bool = False
) -> int:
    with connect(database_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO consensus (
                asset, asset_class, direction, scouts_json,
                signal_ids_json, reasons_json, created_at, dispatched
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                consensus.asset,
                consensus.asset_class.value,
                consensus.direction.value,
                json.dumps(consensus.scout_names, sort_keys=True),
                json.dumps(consensus.signal_ids),
                json.dumps(consensus.reasons, sort_keys=True),
                format_datetime(consensus.created_at),
                1 if dispatched else 0,
            ),
        )
        return int(cursor.lastrowid)


def read_pending_consensus(database_path: Path) -> list[StoredConsensusEvent]:
    with connect(database_path) as connection:
        rows = connection.execute("""
            SELECT * FROM consensus
            WHERE dispatched = 0
            ORDER BY created_at ASC, id ASC
            """).fetchall()
    return [_consensus_from_row(row) for row in rows]


def read_consensus_by_id(
    database_path: Path, consensus_id: int
) -> StoredConsensusEvent | None:
    with connect(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM consensus WHERE id = ?",
            (consensus_id,),
        ).fetchone()
    return _consensus_from_row(row) if row is not None else None


def has_recent_consensus(
    database_path: Path,
    asset: str,
    asset_class: AssetClass,
    direction: Direction,
    since: datetime,
) -> bool:
    with connect(database_path) as connection:
        row = connection.execute(
            """
            SELECT 1 FROM consensus
            WHERE asset = ?
              AND asset_class = ?
              AND direction = ?
              AND created_at >= ?
            LIMIT 1
            """,
            (
                asset,
                asset_class.value,
                direction.value,
                format_datetime(since),
            ),
        ).fetchone()
    return row is not None


def mark_consensus_dispatched(database_path: Path, consensus_id: int) -> None:
    with connect(database_path) as connection:
        connection.execute(
            "UPDATE consensus SET dispatched = 1 WHERE id = ?",
            (consensus_id,),
        )


def insert_dispatch_attempt(
    database_path: Path,
    attempt: DispatchAttempt,
    attempted_at: datetime | None = None,
) -> int:
    with connect(database_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO dispatch_log (
                consensus_id, channel, status, attempted_at, error
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                attempt.consensus_id,
                attempt.channel,
                attempt.status,
                format_datetime(attempted_at or attempt.attempted_at),
                attempt.error,
            ),
        )
        return int(cursor.lastrowid)


def start_agent_run(
    database_path: Path, agent: str, started_at: datetime | None = None
) -> int:
    with connect(database_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO agent_runs (agent, status, started_at)
            VALUES (?, ?, ?)
            """,
            (agent, "running", format_datetime(started_at)),
        )
        return int(cursor.lastrowid)


def finish_agent_run(
    database_path: Path,
    run_id: int,
    status: str,
    finished_at: datetime | None = None,
    error: str | None = None,
) -> None:
    with connect(database_path) as connection:
        connection.execute(
            """
            UPDATE agent_runs
            SET status = ?, finished_at = ?, error = ?
            WHERE id = ?
            """,
            (status, format_datetime(finished_at), error, run_id),
        )


def read_raw_events_by_ids(
    database_path: Path, raw_event_ids: Sequence[int | str]
) -> list[StoredRawEvent]:
    ids = [int(raw_event_id) for raw_event_id in raw_event_ids]
    if not ids:
        return []

    placeholders = ", ".join("?" for _ in ids)
    with connect(database_path) as connection:
        rows = connection.execute(
            f"SELECT * FROM raw_events WHERE id IN ({placeholders}) ORDER BY inserted_at ASC, id ASC",
            tuple(ids),
        ).fetchall()
    return [_raw_event_from_row(row) for row in rows]


def _signal_from_row(row: sqlite3.Row) -> StoredSignal:
    return StoredSignal(
        id=row["id"],
        scout=row["scout"],
        asset=row["asset"],
        asset_class=AssetClass(row["asset_class"]),
        direction=Direction(row["direction"]),
        confidence=row["confidence"],
        reason=row["reason"],
        evidence_ids=[str(value) for value in json.loads(row["evidence_json"])],
        created_at=parse_datetime(row["created_at"]),
    )


def _consensus_from_row(row: sqlite3.Row | None) -> StoredConsensusEvent | None:
    if row is None:
        return None

    return StoredConsensusEvent(
        id=row["id"],
        asset=row["asset"],
        asset_class=AssetClass(row["asset_class"]),
        direction=Direction(row["direction"]),
        scout_names=[str(value) for value in json.loads(row["scouts_json"])],
        signal_ids=[int(value) for value in json.loads(row["signal_ids_json"])],
        reasons=[str(value) for value in json.loads(row["reasons_json"])],
        created_at=parse_datetime(row["created_at"]),
        dispatched=bool(row["dispatched"]),
    )


def _raw_event_from_row(row: sqlite3.Row) -> StoredRawEvent:
    return StoredRawEvent(
        id=row["id"],
        source=row["source"],
        source_id=row["source_id"],
        asset=row["asset"],
        asset_class=AssetClass(row["asset_class"]),
        event_type=row["event_type"],
        occurred_at=parse_datetime(row["occurred_at"]),
        url=row["url"],
        payload=json.loads(row["payload_json"]),
        inserted_at=parse_datetime(row["inserted_at"]),
    )
