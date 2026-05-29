from datetime import datetime, timedelta, timezone
from types import ModuleType
import sys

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


def install_fake_httpx(monkeypatch, response_factory):
    module = ModuleType("httpx")

    def post(url, json, timeout):
        return response_factory(url, json, timeout)

    module.post = post
    monkeypatch.setitem(sys.modules, "httpx", module)


def test_telegram_dispatch_sends_message_and_marks_dispatched(tmp_path, monkeypatch):
    database_path, base_time = build_pending_consensus(tmp_path)

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True, "result": {"message_id": 101}}

    install_fake_httpx(monkeypatch, lambda url, json, timeout: FakeResponse())

    result = run_telegram_dispatch(
        database_path=database_path,
        dry_run=False,
        enabled=True,
        bot_token="bot-token",
        chat_id="chat-id",
        now=base_time + timedelta(minutes=4),
    )

    assert result["status"] == "sent"
    assert result["dispatched_consensus_ids"] == [1]
    assert len(result["attempts"]) == 1
    attempt = result["attempts"][0]
    assert attempt["status"] == "sent"
    assert attempt["dispatched"] is True
    assert attempt["dispatch_log_id"] is not None
    assert len(read_pending_consensus(database_path)) == 0


def test_telegram_dispatch_failure_leaves_consensus_pending(tmp_path, monkeypatch):
    database_path, base_time = build_pending_consensus(tmp_path)

    class FakeResponse:
        def raise_for_status(self):
            raise RuntimeError("telegram transport failure")

        def json(self):
            return {"ok": False, "description": "bad gateway"}

    install_fake_httpx(monkeypatch, lambda url, json, timeout: FakeResponse())

    result = run_telegram_dispatch(
        database_path=database_path,
        dry_run=False,
        enabled=True,
        bot_token="bot-token",
        chat_id="chat-id",
        now=base_time + timedelta(minutes=4),
    )

    assert result["status"] == "partial_failure"
    assert not result["dispatched_consensus_ids"]
    assert len(result["attempts"]) == 1
    attempt = result["attempts"][0]
    assert attempt["status"] == "failed"
    assert attempt["dispatched"] is False
    assert "telegram transport failure" in attempt["error"]
    assert attempt["dispatch_log_id"] is not None
    assert read_pending_consensus(database_path)
