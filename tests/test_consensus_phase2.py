from datetime import datetime, timedelta, timezone

from marketscouts.agents.consensus import run_consensus
from marketscouts.agents.portfolio_drift import run_portfolio_drift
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


def test_consensus_counts_distinct_scouts_and_obeys_cooldown(tmp_path):
    database_path = tmp_path / "state.db"
    init_db(database_path)
    target_path, current_path = write_portfolio_files(tmp_path)
    base_time = datetime(2026, 1, 1, tzinfo=timezone.utc)

    first_portfolio = run_portfolio_drift(
        database_path=database_path,
        target_path=target_path,
        current_path=current_path,
        dry_run=False,
        now=base_time,
    )
    second_portfolio = run_portfolio_drift(
        database_path=database_path,
        target_path=target_path,
        current_path=current_path,
        dry_run=False,
        now=base_time + timedelta(minutes=1),
    )
    demo_result = seed_demo_signals(database_path, now=base_time + timedelta(minutes=2))

    result = run_consensus(
        database_path=database_path,
        now=base_time + timedelta(minutes=3),
    )

    assert result["status"] == "consensus_created"
    assert result["created_count"] == 1

    consensus = result["created_consensus"][0]
    assert consensus["asset"] == "AAPL"
    assert consensus["direction"] == "BULLISH"
    assert consensus["scout_names"] == [
        "portfolio-drift",
        "insider-buys",
        "institutional-holdings",
    ]
    assert consensus["signal_ids"][0] == second_portfolio["signal"]["id"]
    assert len(read_pending_consensus(database_path)) == 1

    follow_up = run_consensus(
        database_path=database_path,
        now=base_time + timedelta(minutes=4),
    )
    assert follow_up["status"] == "no_consensus"
    assert follow_up["created_count"] == 0
    assert demo_result["status"] == "seeded"
    assert first_portfolio["signal"]["asset"] == "AAPL"
