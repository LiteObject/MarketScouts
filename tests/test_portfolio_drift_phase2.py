from datetime import datetime, timezone

from marketscouts.agents.portfolio_drift import run_portfolio_drift
from marketscouts.db import init_db, read_recent_signals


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


def test_portfolio_drift_writes_a_signal(tmp_path):
    database_path = tmp_path / "state.db"
    init_db(database_path)
    target_path, current_path = write_portfolio_files(tmp_path)

    result = run_portfolio_drift(
        database_path=database_path,
        target_path=target_path,
        current_path=current_path,
        dry_run=False,
        now=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )

    assert result["status"] == "signal_written"
    assert result["selected_observation"]["asset"] == "AAPL"
    assert result["signal"]["direction"] == "BULLISH"
    assert result["signal"]["evidence_ids"] == ["1", "2"]
    assert len(result["raw_event_groups"]) == 3
    assert (
        len(
            read_recent_signals(
                database_path, days=1, now=datetime(2026, 1, 1, tzinfo=timezone.utc)
            )
        )
        == 1
    )
