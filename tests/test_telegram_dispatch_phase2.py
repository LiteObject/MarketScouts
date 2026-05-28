from datetime import datetime, timedelta, timezone

from marketscouts.agents.consensus import run_consensus
from marketscouts.agents.portfolio_drift import run_portfolio_drift
from marketscouts.agents.telegram_dispatch import run_telegram_dispatch
from marketscouts.db import init_db, read_pending_consensus
from marketscouts.demo import seed_demo_signals


def write_portfolio_files(tmp_path):
    target_path = tmp_path / "portfolio_target.json"
    current_path = tmp_path / "portfolio_current.json"

    target_path.write_text(
        """
{
  "allocations": [
    { "asset": "AAPL", "asset_class": "equity", "target_percent": 40.0 },
    { "asset": "MSFT", "asset_class": "equity", "target_percent": 35.0 },
    { "asset": "BTC", "asset_class": "crypto", "target_percent": 25.0 }
  ]
}
""",
        encoding="utf-8",
    )
    current_path.write_text(
        """
{
  "holdings": [
    { "asset": "AAPL", "asset_class": "equity", "current_value_usd": 20000.0 },
    { "asset": "MSFT", "asset_class": "equity", "current_value_usd": 50000.0 },
    { "asset": "BTC", "asset_class": "crypto", "current_value_usd": 30000.0 }
  ]
}
""",
        encoding="utf-8",
    )

    return target_path, current_path


def build_pending_consensus(tmp_path):
    database_path = tmp_path / "state.db"
    init_db(database_path)
    target_path, current_path = write_portfolio_files(tmp_path)
    base_time = datetime(2026, 1, 1, tzinfo=timezone.utc)

    run_portfolio_drift(
        database_path=database_path,
        target_path=target_path,
        current_path=current_path,
        dry_run=False,
        now=base_time,
    )
    run_portfolio_drift(
        database_path=database_path,
        target_path=target_path,
        current_path=current_path,
        dry_run=False,
        now=base_time + timedelta(minutes=1),
    )
    seed_demo_signals(database_path, now=base_time + timedelta(minutes=2))
    run_consensus(
        database_path=database_path,
        now=base_time + timedelta(minutes=3),
    )
    return database_path, base_time


def test_telegram_dispatch_dry_run_records_attempt(tmp_path):
    database_path, base_time = build_pending_consensus(tmp_path)

    result = run_telegram_dispatch(
        database_path=database_path,
        dry_run=True,
        enabled=True,
        now=base_time + timedelta(minutes=4),
    )

    assert result["status"] == "dry_run"
    assert len(result["attempts"]) == 1
    attempt = result["attempts"][0]
    assert attempt["dispatched"] is False
    assert attempt["dispatch_log_id"] is not None
    assert "demo://insider-buys" in attempt["message"]
    assert "portfolio_target.json" in attempt["message"]
    assert len(read_pending_consensus(database_path)) == 1
