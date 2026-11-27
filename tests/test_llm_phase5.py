import pytest

from marketscouts.llm import (
    BoundedClassificationResult,
    LLMClassificationError,
    LLMUnavailableError,
    build_repair_user_prompt,
    classify_bounded_json,
    load_prompt_template,
    prepare_classification_request,
    resolve_model_name,
    resolve_provider_name,
)


class FakeHttpResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def test_prepare_classification_request_includes_exact_evidence_payload():
    evidence_json = """
{
  "asset": "AAPL",
  "supporting_evidence_ids": ["1", "2"]
}
""".strip()

    request = prepare_classification_request(
        evidence_json, prompt_name="scout_classification"
    )

    assert evidence_json in request.user_prompt
    assert "Use only the evidence payload above." in request.user_prompt
    assert "Do not recommend trades." in request.system_prompt
    assert "Return schema:" in request.system_prompt
    assert "Previous response" in build_repair_user_prompt(evidence_json, "bad json")


def test_resolve_provider_and_model_defaults_to_deepseek():
    assert resolve_provider_name(None, {}) == "deepseek"
    assert resolve_provider_name("claude", {}) == "anthropic"
    assert resolve_model_name(None, {}, use_fast=False) == "deepseek-chat"
    assert resolve_model_name(None, {}, use_fast=True) == "deepseek-chat"
    assert (
        resolve_model_name(None, {}, use_fast=False, provider="ollama") == "qwen3.6:27b"
    )


def test_classify_bounded_json_repairs_invalid_json_once(monkeypatch):
    evidence_json = """
{
  "asset": "AAPL",
  "supporting_evidence_ids": ["1"]
}
""".strip()

    calls: list[dict[str, object]] = []
    responses = [
        FakeHttpResponse({"message": {"role": "assistant", "content": "not json"}}),
        FakeHttpResponse(
            {
                "message": {
                    "role": "assistant",
                    "content": '{"asset":"AAPL","direction":"BULLISH","confidence":5,"reason":"CEO buy","supporting_evidence_ids":["1"]}',
                }
            }
        ),
    ]

    def fake_post_json(url, payload, **kwargs):
        calls.append({"url": url, "payload": payload, **kwargs})
        return responses.pop(0)

    monkeypatch.setattr("marketscouts.llm._post_json", fake_post_json)

    result = classify_bounded_json(
        evidence_json,
        provider="ollama",
        prompt_name="scout_classification",
        model="fake-model",
    )

    assert result == BoundedClassificationResult(
        asset="AAPL",
        direction="BULLISH",
        confidence=5,
        reason="CEO buy",
        supporting_evidence_ids=["1"],
    )
    assert len(calls) == 2
    assert calls[0]["url"].endswith("/api/chat")
    assert calls[0]["payload"]["messages"][0]["role"] == "system"
    assert evidence_json in calls[0]["payload"]["messages"][1]["content"]
    assert "Previous response:" in calls[1]["payload"]["messages"][1]["content"]
    assert (
        "Return only the corrected JSON object"
        in calls[1]["payload"]["messages"][1]["content"]
    )


def test_classify_bounded_json_supports_anthropic_provider(monkeypatch):
    evidence_json = '{"asset":"AAPL","supporting_evidence_ids":["1"]}'
    calls: list[dict[str, object]] = []

    def fake_post_json(url, payload, **kwargs):
        calls.append({"url": url, "payload": payload, **kwargs})
        return FakeHttpResponse(
            {
                "content": [
                    {
                        "type": "text",
                        "text": '{"asset":"AAPL","direction":"BULLISH","confidence":4,"reason":"Local test","supporting_evidence_ids":["1"]}',
                    }
                ]
            }
        )

    monkeypatch.setattr("marketscouts.llm._post_json", fake_post_json)

    result = classify_bounded_json(
        evidence_json,
        provider="anthropic",
        api_key="test-key",
        model="claude-3-5-sonnet-latest",
    )

    assert result.asset == "AAPL"
    assert result.direction == "BULLISH"
    assert calls[0]["url"].endswith("/v1/messages")
    assert calls[0]["headers"]["x-api-key"] == "test-key"
    assert calls[0]["payload"]["system"].startswith("You classify")


def test_classify_bounded_json_uses_fallback_when_provider_request_fails(monkeypatch):
    evidence_json = '{"asset":"FED_POLICY","supporting_evidence_ids":["7"]}'

    def fallback(payload_json: str) -> BoundedClassificationResult:
        assert payload_json == evidence_json
        return BoundedClassificationResult(
            asset="FED_POLICY",
            direction="NEUTRAL",
            confidence=1,
            reason="fallback",
            supporting_evidence_ids=["7"],
        )

    def fake_post_json(*args, **kwargs):
        raise LLMClassificationError("request failed")

    monkeypatch.setattr("marketscouts.llm._post_json", fake_post_json)

    result = classify_bounded_json(
        evidence_json,
        provider="ollama",
        fallback=fallback,
    )

    assert result.asset == "FED_POLICY"
    assert result.direction == "NEUTRAL"
    assert result.reason == "fallback"


def test_classify_bounded_json_raises_after_retry_when_response_stays_invalid(
    monkeypatch,
):
    evidence_json = '{"asset":"AAPL","supporting_evidence_ids":["1"]}'

    calls = []

    def fake_post_json(url, payload, **kwargs):
        calls.append({"url": url, "payload": payload, "kwargs": kwargs})
        return FakeHttpResponse(
            {"message": {"role": "assistant", "content": "still not json"}}
        )

    monkeypatch.setattr("marketscouts.llm._post_json", fake_post_json)

    with pytest.raises(LLMClassificationError):
        classify_bounded_json(
            evidence_json,
            provider="ollama",
            prompt_name="scout_classification",
            model="fake-model",
        )

    assert len(calls) == 2


def test_classify_bounded_json_supports_deepseek_provider(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    evidence_json = '{"asset":"AAPL","supporting_evidence_ids":["1"]}'
    calls: list[dict[str, object]] = []

    def fake_post_json(url, payload, **kwargs):
        calls.append({"url": url, "payload": payload, **kwargs})
        return FakeHttpResponse(
            {
                "choices": [
                    {
                        "message": {
                            "content": '{"asset":"AAPL","direction":"BULLISH","confidence":4,"reason":"DeepSeek test","supporting_evidence_ids":["1"]}'
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr("marketscouts.llm._post_json", fake_post_json)

    result = classify_bounded_json(
        evidence_json,
        provider="deepseek",
        prompt_name="scout_classification",
    )

    assert result.asset == "AAPL"
    assert result.direction == "BULLISH"
    assert calls[0]["url"] == "https://api.deepseek.com/chat/completions"
    assert calls[0]["headers"]["Authorization"] == "Bearer test-key"
    assert calls[0]["payload"]["model"] == "deepseek-chat"
    assert calls[0]["payload"]["response_format"] == {"type": "json_object"}


def test_deepseek_requires_api_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    with pytest.raises(LLMUnavailableError):
        classify_bounded_json(
            '{"asset":"AAPL","supporting_evidence_ids":["1"]}',
            provider="deepseek",
        )


def test_load_prompt_template_reads_phase5_templates():
    assert "Return schema:" in load_prompt_template("scout_classification")
    assert "Federal Reserve communication excerpts" in load_prompt_template(
        "fed_classification"
    )
