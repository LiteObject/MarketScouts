from datetime import datetime, timezone

from marketscouts.agents import llm_refinement
from marketscouts.agents.llm_refinement import (
    apply_llm_result_to_payload,
    refine_signal_with_llm,
)
from marketscouts.agents.portfolio_drift import run_portfolio_drift
from marketscouts.db import init_db, read_recent_signals
from marketscouts.llm import (
    BoundedClassificationResult,
    LLMClassificationError,
    LLMUnavailableError,
)
from marketscouts.models import AssetClass, Direction, Signal

BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


def make_signal() -> Signal:
    return Signal(
        scout="portfolio-drift",
        asset="AAPL",
        asset_class=AssetClass.equity,
        direction=Direction.bullish,
        confidence=3,
        reason="Deterministic drift reason.",
        evidence_ids=["1", "2"],
        created_at=BASE_TIME,
    )


def test_refine_signal_with_llm_uses_model_result(monkeypatch):
    calls: dict[str, object] = {}

    def fake_classify(evidence, **kwargs):
        calls["evidence"] = evidence
        calls["kwargs"] = kwargs
        return BoundedClassificationResult(
            asset="AAPL",
            direction=Direction.bearish,
            confidence=5,
            reason="DeepSeek sees a bearish setup.",
            supporting_evidence_ids=["1"],
        )

    monkeypatch.setattr(llm_refinement, "classify_bounded_evidence", fake_classify)

    signal, metadata = refine_signal_with_llm(
        make_signal(),
        {"scout": "portfolio-drift", "asset": "AAPL"},
        enabled=True,
        model_settings={"provider": "deepseek", "default": "deepseek-chat"},
    )

    assert signal.direction == Direction.bearish
    assert signal.confidence == 5
    assert signal.reason == "DeepSeek sees a bearish setup."
    assert signal.asset == "AAPL"
    assert metadata["status"] == "used"
    assert metadata["provider"] == "deepseek"
    assert metadata["model"] == "deepseek-chat"
    assert metadata["deterministic_direction"] == "BULLISH"
    assert metadata["llm_direction"] == "BEARISH"
    assert metadata["asset_mismatch"] is False
    assert calls["kwargs"]["prompt_name"] == "scout_classification"

    payload = apply_llm_result_to_payload(
        {"direction": "BULLISH", "confidence": 3, "reason": "old"},
        signal,
        metadata,
    )
    assert payload["direction"] == "BEARISH"
    assert payload["confidence"] == 5
    assert payload["llm"]["status"] == "used"


def test_refine_signal_with_llm_falls_back_on_unavailable_provider(monkeypatch):
    def fake_classify(*args, **kwargs):
        raise LLMUnavailableError("no key")

    monkeypatch.setattr(llm_refinement, "classify_bounded_evidence", fake_classify)

    original = make_signal()
    signal, metadata = refine_signal_with_llm(
        original,
        {"scout": "portfolio-drift"},
        enabled=True,
        model_settings={"provider": "deepseek"},
    )

    assert signal is original
    assert signal.direction == Direction.bullish
    assert metadata["status"] == "fallback"
    assert metadata["error"] == "no key"


def test_refine_signal_with_llm_falls_back_on_invalid_response(monkeypatch):
    def fake_classify(*args, **kwargs):
        raise LLMClassificationError("bad JSON")

    monkeypatch.setattr(llm_refinement, "classify_bounded_evidence", fake_classify)

    original = make_signal()
    signal, metadata = refine_signal_with_llm(
        original,
        {"scout": "portfolio-drift"},
        enabled=True,
        model_settings={"provider": "deepseek"},
    )

    assert signal is original
    assert metadata["status"] == "fallback"
    assert metadata["error"] == "bad JSON"


def test_refine_signal_with_llm_disabled_skips_provider(monkeypatch):
    def fake_classify(*args, **kwargs):
        raise AssertionError("LLM should not be called when disabled")

    monkeypatch.setattr(llm_refinement, "classify_bounded_evidence", fake_classify)

    original = make_signal()
    signal, metadata = refine_signal_with_llm(
        original,
        {"scout": "portfolio-drift"},
        enabled=False,
        model_settings={"provider": "deepseek"},
    )

    assert signal is original
    assert metadata["status"] == "disabled"


def test_portfolio_drift_uses_llm_direction(tmp_path, monkeypatch):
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
    database_path = tmp_path / "state.db"
    init_db(database_path)

    def fake_classify(evidence, **_kwargs):
        assert "observations" in evidence
        return BoundedClassificationResult(
            asset="AAPL",
            direction=Direction.bearish,
            confidence=4,
            reason="LLM overrode the deterministic drift direction.",
            supporting_evidence_ids=["1", "2"],
        )

    monkeypatch.setattr(llm_refinement, "classify_bounded_evidence", fake_classify)

    result = run_portfolio_drift(
        database_path=database_path,
        target_path=target_path,
        current_path=current_path,
        dry_run=False,
        now=BASE_TIME,
        model_settings={"provider": "deepseek", "default": "deepseek-chat"},
        use_llm=True,
    )

    assert result["status"] == "signal_written"
    assert result["signal"]["direction"] == "BEARISH"
    assert result["signal"]["llm"]["status"] == "used"
    stored = read_recent_signals(database_path, days=1, now=BASE_TIME)
    assert len(stored) == 1
    assert stored[0].direction == Direction.bearish
    assert stored[0].confidence == 4
