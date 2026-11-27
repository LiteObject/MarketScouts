from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import json
import os
import re
from types import SimpleNamespace
from typing import Any, Callable

import httpx
from pydantic import BaseModel, Field, ValidationError

from .models import Direction

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
DEFAULT_PROMPT_NAME = "scout_classification"
DEFAULT_PROVIDER_NAME = "deepseek"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"
DEFAULT_DEEPSEEK_FAST_MODEL = "deepseek-chat"
DEFAULT_OLLAMA_MODEL = "qwen3.6:27b"
DEFAULT_OLLAMA_FAST_MODEL = "qwen3.5:latest"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-5"
DEFAULT_ANTHROPIC_FAST_MODEL = "claude-haiku-4-5"
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
DEFAULT_DEEPSEEK_API_KEY_ENV = "DEEPSEEK_API_KEY"
DEFAULT_ANTHROPIC_API_KEY_ENV = "ANTHROPIC_API_KEY"
DEFAULT_TIMEOUT_SECONDS = 120.0

# Backwards-compatible aliases for callers that import the old names.
DEFAULT_MODEL_NAME = DEFAULT_DEEPSEEK_MODEL
DEFAULT_FAST_MODEL_NAME = DEFAULT_DEEPSEEK_FAST_MODEL


class LLMUnavailableError(RuntimeError):
    """Raised when bounded classification cannot reach a model."""


class LLMClassificationError(RuntimeError):
    """Raised when the LLM response cannot be validated."""


@dataclass(frozen=True)
class ClassificationRequest:
    system_prompt: str
    user_prompt: str


class BoundedClassificationResult(BaseModel):
    asset: str
    direction: Direction
    confidence: int = Field(ge=1, le=5)
    reason: str
    supporting_evidence_ids: list[str] = Field(default_factory=list)


def load_prompt_template(prompt_name: str = DEFAULT_PROMPT_NAME) -> str:
    prompt_path = PROMPTS_DIR / f"{prompt_name}.md"
    if not prompt_path.exists():
        raise LLMClassificationError(f"Prompt template not found: {prompt_path}")
    return prompt_path.read_text(encoding="utf-8").strip()


def build_classification_user_prompt(evidence_json: str) -> str:
    return (
        "Evidence payload:\n"
        f"{evidence_json}\n\n"
        "Use only the evidence payload above.\n"
        "Return exactly one JSON object matching the schema in the system prompt."
    )


def build_repair_user_prompt(evidence_json: str, previous_response: str) -> str:
    return (
        "The previous response was not valid JSON or did not match the schema.\n"
        "Return only the corrected JSON object with no markdown fences or extra text.\n\n"
        "Evidence payload:\n"
        f"{evidence_json}\n\n"
        "Previous response:\n"
        f"{previous_response}\n"
    )


def prepare_classification_request(
    evidence_json: str,
    prompt_name: str = DEFAULT_PROMPT_NAME,
) -> ClassificationRequest:
    return ClassificationRequest(
        system_prompt=load_prompt_template(prompt_name),
        user_prompt=build_classification_user_prompt(evidence_json),
    )


def serialize_evidence_payload(evidence: Any) -> str:
    return json.dumps(evidence, ensure_ascii=False, indent=2, default=str)


def classify_bounded_evidence(
    evidence: Any,
    *,
    provider: str | None = None,
    prompt_name: str = DEFAULT_PROMPT_NAME,
    model: str | None = None,
    model_settings: Mapping[str, Any] | None = None,
    use_fast: bool = False,
    api_key: str | None = None,
    api_key_env: str | None = None,
    base_url: str | None = None,
    client: Any | None = None,
    timeout_seconds: float | None = None,
    max_tokens: int = 512,
    fallback: Callable[[str], BoundedClassificationResult] | None = None,
) -> BoundedClassificationResult:
    evidence_json = serialize_evidence_payload(evidence)
    return classify_bounded_json(
        evidence_json,
        provider=provider,
        prompt_name=prompt_name,
        model=model,
        model_settings=model_settings,
        use_fast=use_fast,
        api_key=api_key,
        api_key_env=api_key_env,
        base_url=base_url,
        client=client,
        timeout_seconds=timeout_seconds,
        max_tokens=max_tokens,
        fallback=fallback,
    )


def classify_bounded_json(
    evidence_json: str,
    *,
    provider: str | None = None,
    prompt_name: str = DEFAULT_PROMPT_NAME,
    model: str | None = None,
    model_settings: Mapping[str, Any] | None = None,
    use_fast: bool = False,
    api_key: str | None = None,
    api_key_env: str | None = None,
    base_url: str | None = None,
    client: Any | None = None,
    timeout_seconds: float | None = None,
    max_tokens: int = 512,
    fallback: Callable[[str], BoundedClassificationResult] | None = None,
) -> BoundedClassificationResult:
    request = prepare_classification_request(evidence_json, prompt_name=prompt_name)
    effective_provider = resolve_provider_name(provider, model_settings=model_settings)
    effective_model = resolve_model_name(
        model=model,
        model_settings=model_settings,
        use_fast=use_fast,
        provider=effective_provider,
    )
    effective_base_url = resolve_base_url(
        provider=effective_provider,
        model_settings=model_settings,
        base_url=base_url,
    )
    effective_timeout_seconds = resolve_timeout_seconds(
        timeout_seconds=timeout_seconds,
        model_settings=model_settings,
        provider=effective_provider,
    )
    effective_api_key = resolve_api_key(
        provider=effective_provider,
        model_settings=model_settings,
        api_key=api_key,
        api_key_env=api_key_env,
    )

    if effective_provider not in {"ollama", "anthropic", "deepseek"}:
        if fallback is not None:
            return fallback(evidence_json)
        raise LLMUnavailableError(f"Unsupported LLM provider: {effective_provider}")

    if (
        effective_provider in {"anthropic", "deepseek"}
        and not effective_api_key
        and client is None
    ):
        provider_label = {
            "anthropic": "Anthropic",
            "deepseek": "DeepSeek",
        }[effective_provider]
        if fallback is not None:
            return fallback(evidence_json)
        raise LLMUnavailableError(
            f"{provider_label} provider selected but no API key was configured."
        )

    effective_client = client or _build_llm_client(
        provider=effective_provider,
        api_key=effective_api_key,
        base_url=effective_base_url,
        timeout_seconds=effective_timeout_seconds,
    )
    if effective_client is None:
        if fallback is not None:
            return fallback(evidence_json)
        raise LLMUnavailableError(
            f"{effective_provider.title()} provider is not configured."
        )

    try:
        response_text = _run_classification(
            effective_client,
            model=effective_model,
            system_prompt=request.system_prompt,
            user_prompt=request.user_prompt,
            max_tokens=max_tokens,
        )
        return _parse_classification_result(response_text)
    except LLMClassificationError as first_error:
        try:
            repair_text = _run_classification(
                effective_client,
                model=effective_model,
                system_prompt=request.system_prompt,
                user_prompt=build_repair_user_prompt(evidence_json, str(first_error)),
                max_tokens=max_tokens,
            )
            return _parse_classification_result(repair_text)
        except LLMClassificationError as second_error:
            if fallback is not None:
                return fallback(evidence_json)
            raise LLMClassificationError(
                "LLM classification failed after a repair retry."
            ) from second_error


def resolve_provider_name(
    provider: str | None = None,
    model_settings: Mapping[str, Any] | None = None,
) -> str:
    if provider:
        candidate = provider.strip().lower()
    elif model_settings and model_settings.get("provider"):
        candidate = str(model_settings["provider"]).strip().lower()
    else:
        candidate = DEFAULT_PROVIDER_NAME

    aliases = {
        "claude": "anthropic",
        "anthropic": "anthropic",
        "deepseek": "deepseek",
        "deep-seek": "deepseek",
        "ollama": "ollama",
    }
    return aliases.get(candidate, candidate)


def resolve_model_name(
    model: str | None = None,
    model_settings: Mapping[str, Any] | None = None,
    *,
    use_fast: bool = False,
    provider: str | None = None,
) -> str:
    if model:
        return model

    if model_settings:
        if use_fast and model_settings.get("fast"):
            return str(model_settings["fast"])
        if model_settings.get("default"):
            return str(model_settings["default"])

    return _default_model_name(provider, use_fast=use_fast)


def _default_model_name(provider: str | None, *, use_fast: bool) -> str:
    effective_provider = resolve_provider_name(provider)
    if effective_provider == "ollama":
        return DEFAULT_OLLAMA_FAST_MODEL if use_fast else DEFAULT_OLLAMA_MODEL
    if effective_provider == "anthropic":
        return DEFAULT_ANTHROPIC_FAST_MODEL if use_fast else DEFAULT_ANTHROPIC_MODEL
    return DEFAULT_DEEPSEEK_FAST_MODEL if use_fast else DEFAULT_DEEPSEEK_MODEL


def resolve_base_url(
    provider: str,
    model_settings: Mapping[str, Any] | None = None,
    base_url: str | None = None,
) -> str:
    provider_settings = _resolve_provider_settings(provider, model_settings)
    for candidate in (
        base_url,
        _string_setting(provider_settings, "base_url"),
        _string_setting(model_settings, "base_url"),
    ):
        if candidate:
            return candidate

    if provider == "anthropic":
        return DEFAULT_ANTHROPIC_BASE_URL
    if provider == "deepseek":
        return DEFAULT_DEEPSEEK_BASE_URL
    return DEFAULT_OLLAMA_BASE_URL


def resolve_api_key(
    provider: str,
    model_settings: Mapping[str, Any] | None = None,
    api_key: str | None = None,
    api_key_env: str | None = None,
) -> str | None:
    if api_key:
        return api_key
    if provider == "ollama":
        return None

    default_env = (
        DEFAULT_DEEPSEEK_API_KEY_ENV
        if provider == "deepseek"
        else DEFAULT_ANTHROPIC_API_KEY_ENV
    )
    provider_settings = _resolve_provider_settings(provider, model_settings)
    env_name = (
        api_key_env
        or _string_setting(provider_settings, "api_key_env")
        or _string_setting(model_settings, "api_key_env")
        or default_env
    )
    return os.environ.get(env_name) or None


def resolve_timeout_seconds(
    timeout_seconds: float | None = None,
    model_settings: Mapping[str, Any] | None = None,
    *,
    provider: str | None = None,
) -> float:
    if timeout_seconds is not None:
        return float(timeout_seconds)

    provider_settings = _resolve_provider_settings(provider, model_settings)
    for settings in (provider_settings, model_settings):
        value = _number_setting(settings, "timeout_seconds")
        if value is not None:
            return value

    return DEFAULT_TIMEOUT_SECONDS


def _resolve_provider_settings(
    provider: str | None,
    model_settings: Mapping[str, Any] | None,
) -> Mapping[str, Any]:
    if not provider or not model_settings:
        return {}

    provider_settings = model_settings.get(provider)
    if isinstance(provider_settings, Mapping):
        return provider_settings
    return {}


def _string_setting(
    settings: Mapping[str, Any] | None,
    key: str,
) -> str | None:
    if not settings:
        return None
    value = settings.get(key)
    if isinstance(value, str) and value.strip():
        return value
    return None


def _number_setting(
    settings: Mapping[str, Any] | None,
    key: str,
) -> float | None:
    if not settings:
        return None
    value = settings.get(key)
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _build_llm_client(
    *,
    provider: str,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> Any | None:
    if provider not in {"ollama", "anthropic", "deepseek"}:
        return None

    return _LLMHttpClient(
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
    )


@dataclass(frozen=True)
class _LLMHttpClient:
    provider: str
    base_url: str | None
    api_key: str | None
    timeout_seconds: float

    @property
    def messages(self) -> _LLMMessages:
        return _LLMMessages(
            provider=self.provider,
            base_url=self.base_url,
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
        )


@dataclass(frozen=True)
class _LLMMessages:
    provider: str
    base_url: str | None
    api_key: str | None
    timeout_seconds: float

    def create(
        self,
        *,
        model: str,
        max_tokens: int,
        system: str,
        temperature: float = 0,
        messages: list[dict[str, str]],
        **_: Any,
    ) -> Any:
        if self.provider == "ollama":
            return self._create_ollama_response(
                model=model,
                max_tokens=max_tokens,
                system=system,
                temperature=temperature,
                messages=messages,
            )
        if self.provider == "anthropic":
            return self._create_anthropic_response(
                model=model,
                max_tokens=max_tokens,
                system=system,
                temperature=temperature,
                messages=messages,
            )
        if self.provider == "deepseek":
            return self._create_deepseek_response(
                model=model,
                max_tokens=max_tokens,
                system=system,
                temperature=temperature,
                messages=messages,
            )
        raise LLMUnavailableError(f"Unsupported LLM provider: {self.provider}")

    def _create_ollama_response(
        self,
        *,
        model: str,
        max_tokens: int,
        system: str,
        temperature: float,
        messages: list[dict[str, str]],
    ) -> Any:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                *messages,
            ],
            "stream": False,
            "format": "json",
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
            },
        }
        response = _post_json(
            f"{(self.base_url or DEFAULT_OLLAMA_BASE_URL).rstrip('/')}/api/chat",
            payload,
            timeout_seconds=self.timeout_seconds,
        )
        return SimpleNamespace(
            content=[{"text": _extract_http_response_text(response)}]
        )

    def _create_deepseek_response(
        self,
        *,
        model: str,
        max_tokens: int,
        system: str,
        temperature: float,
        messages: list[dict[str, str]],
    ) -> Any:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                *messages,
            ],
            "stream": False,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        headers = {
            "Authorization": f"Bearer {self.api_key or ''}",
            "Content-Type": "application/json",
        }
        response = _post_json(
            f"{(self.base_url or DEFAULT_DEEPSEEK_BASE_URL).rstrip('/')}/chat/completions",
            payload,
            headers=headers,
            timeout_seconds=self.timeout_seconds,
        )
        return SimpleNamespace(
            content=[{"text": _extract_http_response_text(response)}]
        )

    def _create_anthropic_response(
        self,
        *,
        model: str,
        max_tokens: int,
        system: str,
        temperature: float,
        messages: list[dict[str, str]],
    ) -> Any:
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system,
            "messages": messages,
        }
        headers = {
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        if self.api_key:
            headers["x-api-key"] = self.api_key

        response = _post_json(
            f"{(self.base_url or DEFAULT_ANTHROPIC_BASE_URL).rstrip('/')}/v1/messages",
            payload,
            headers=headers,
            timeout_seconds=self.timeout_seconds,
        )
        return SimpleNamespace(
            content=[{"text": _extract_http_response_text(response)}]
        )


def _post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: Mapping[str, str] | None = None,
    timeout_seconds: float,
) -> Any:
    timeout = httpx.Timeout(timeout_seconds)
    try:
        with httpx.Client(timeout=timeout) as http_client:
            response = http_client.post(url, headers=headers, json=payload)
            _raise_for_status(response)
            return response
    except httpx.HTTPError as exc:
        raise LLMClassificationError(f"LLM provider request failed: {exc}") from exc


def _raise_for_status(response: Any) -> None:
    raise_for_status = getattr(response, "raise_for_status", None)
    if callable(raise_for_status):
        raise_for_status()


def _extract_http_response_text(response: Any) -> str:
    json_loader = getattr(response, "json", None)
    if callable(json_loader):
        try:
            payload = json_loader()
        except ValueError as exc:
            raise LLMClassificationError(
                "Unable to read text from the LLM response."
            ) from exc
        if isinstance(payload, dict):
            output_text = payload.get("output_text")
            if isinstance(output_text, str) and output_text.strip():
                return output_text

            message = payload.get("message")
            if isinstance(message, dict):
                content = message.get("content")
                if isinstance(content, str) and content.strip():
                    return content

            choices = payload.get("choices")
            if isinstance(choices, list):
                for choice in choices:
                    if isinstance(choice, dict):
                        message = choice.get("message")
                        if isinstance(message, dict):
                            content = message.get("content")
                            if isinstance(content, str) and content.strip():
                                return content

            content = payload.get("content")
            if isinstance(content, list):
                parts: list[str] = []
                for block in content:
                    if isinstance(block, dict):
                        text_value = block.get("text")
                        if isinstance(text_value, str):
                            parts.append(text_value)
                if parts:
                    return "".join(parts)

        if isinstance(payload, str):
            return payload

    text_value = getattr(response, "text", None)
    if isinstance(text_value, str) and text_value.strip():
        return text_value

    raise LLMClassificationError("Unable to read text from the LLM response.")


def _run_classification(
    client: Any,
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int,
) -> str:
    response = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system_prompt,
        temperature=0,
        messages=[{"role": "user", "content": user_prompt}],
    )
    return _extract_message_text(response)


def _extract_message_text(response: Any) -> str:
    if isinstance(response, str):
        return response

    for attribute_name in ("output_text", "text"):
        attribute_value = getattr(response, attribute_name, None)
        if isinstance(attribute_value, str) and attribute_value.strip():
            return attribute_value

    content = getattr(response, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
                continue
            if isinstance(block, dict):
                text_value = block.get("text")
                if isinstance(text_value, str):
                    parts.append(text_value)
                continue
            text_value = getattr(block, "text", None)
            if isinstance(text_value, str):
                parts.append(text_value)
        if parts:
            return "".join(parts)

    raise LLMClassificationError("Unable to read text from the LLM response.")


def _parse_classification_result(response_text: str) -> BoundedClassificationResult:
    candidate = _extract_json_candidate(response_text)
    try:
        payload = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise LLMClassificationError("LLM response was not valid JSON.") from exc

    try:
        return _validate_result_model(payload)
    except ValidationError as exc:
        raise LLMClassificationError("LLM response did not match the schema.") from exc


def _extract_json_candidate(response_text: str) -> str:
    stripped = _strip_code_fences(response_text).strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        return stripped

    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end != -1 and end > start:
        return stripped[start : end + 1]

    return stripped


def _strip_code_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"\s*```$", "", stripped)
    return stripped.strip()


def _validate_result_model(payload: Any) -> BoundedClassificationResult:
    try:
        return BoundedClassificationResult.model_validate(payload)
    except AttributeError:
        pass
    return BoundedClassificationResult.parse_obj(payload)
