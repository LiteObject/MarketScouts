import json
from datetime import datetime, timezone
from pathlib import Path

from marketscouts.agents.onchain_whales import run_onchain_whales
from marketscouts.db import init_db, read_raw_events_by_ids, read_recent_signals
from marketscouts.models import Direction
from marketscouts.sources.onchain import (
    classify_transfer_direction,
    normalize_whale_alert_payload,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "phase4"
BASE_TIME = datetime(2026, 1, 3, tzinfo=timezone.utc)


def test_onchain_payload_normalization_and_direction_classification():
    payload = json.loads(
        (FIXTURE_DIR / "onchain_whale_transfers.json").read_text(encoding="utf-8")
    )
    transfers = normalize_whale_alert_payload(payload)

    assert len(transfers) == 2
    assert transfers[0].asset == "BTC"
    assert classify_transfer_direction(transfers[0]) == Direction.bullish


def test_onchain_runner_skips_without_api_key(tmp_path):
    database_path = tmp_path / "state.db"
    init_db(database_path)

    result = run_onchain_whales(
        database_path=database_path,
        api_key=None,
        transfers=None,
        dry_run=False,
        now=BASE_TIME,
    )

    assert result["status"] == "skipped_no_api_key"
    assert result["selected_signal"] is None


def test_onchain_runner_writes_a_bullish_signal(tmp_path):
    database_path = tmp_path / "state.db"
    init_db(database_path)
    payload = json.loads(
        (FIXTURE_DIR / "onchain_whale_transfers.json").read_text(encoding="utf-8")
    )
    transfers = normalize_whale_alert_payload(payload)

    result = run_onchain_whales(
        database_path=database_path,
        transfers=transfers,
        dry_run=False,
        now=BASE_TIME,
    )

    assert result["status"] == "signal_written"
    assert result["selected_signal"]["asset"] == "BTC"
    assert result["selected_signal"]["direction"] == "BULLISH"
    assert result["selected_signal"]["confidence"] >= 2
    assert len(result["selected_signal"]["evidence_ids"]) == 2
    assert result["raw_event_count"] == 2

    signals = read_recent_signals(database_path, days=1, now=BASE_TIME)
    assert len(signals) == 1
    assert signals[0].scout == "onchain-whales"

    raw_events = read_raw_events_by_ids(
        database_path, result["selected_signal"]["evidence_ids"]
    )
    assert [event.payload["direction"] for event in raw_events] == [
        "BULLISH",
        "BULLISH",
    ]
