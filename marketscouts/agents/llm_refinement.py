from __future__ import annotations

from typing import Any, Mapping

from ..llm import (
    LLMClassificationError,
    LLMUnavailableError,
    classify_bounded_evidence,
    resolve_model_name,
    resolve_provider_name,
)
from ..models import Signal

DEFAULT_PROMPT_NAME = "scout_classification"


def refine_signal_with_llm(
    signal: Signal,
    evidence: Any,
    *,
    enabled: bool,
    model_settings: Mapping[str, Any] | None,
    prompt_name: str = DEFAULT_PROMPT_NAME,
) -> tuple[Signal, dict[str, Any]]:
    """Refine a deterministic signal with a bounded LLM classification.

    The deterministic result is always kept as the fallback so a missing
    provider, network failure, or invalid response never aborts a scout run.
    """
    provider = resolve_provider_name(None, model_settings=model_settings)
    model = resolve_model_name(None, model_settings)
    metadata: dict[str, Any] = {
        "enabled": enabled,
        "provider": provider,
        "model": model,
        "deterministic_direction": signal.direction.value,
        "deterministic_confidence": signal.confidence,
    }

    if not enabled:
        metadata["status"] = "disabled"
        return signal, metadata

    try:
        result = classify_bounded_evidence(
            evidence,
            prompt_name=prompt_name,
            model_settings=model_settings,
        )
    except (LLMUnavailableError, LLMClassificationError) as exc:
        metadata["status"] = "fallback"
        metadata["error"] = str(exc)
        return signal, metadata
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # Defensive: never let LLM plumbing break a scout run.
        metadata["status"] = "fallback"
        metadata["error"] = f"{type(exc).__name__}: {exc}"
        return signal, metadata

    refined = Signal(
        scout=signal.scout,
        asset=signal.asset,
        asset_class=signal.asset_class,
        direction=result.direction,
        confidence=result.confidence,
        reason=result.reason,
        evidence_ids=list(signal.evidence_ids),
        created_at=signal.created_at,
    )
    metadata.update(
        {
            "status": "used",
            "llm_asset": result.asset,
            "llm_direction": result.direction.value,
            "llm_confidence": result.confidence,
            "asset_mismatch": result.asset.strip().upper()
            != signal.asset.strip().upper(),
        }
    )
    return refined, metadata


def apply_llm_result_to_payload(
    payload: dict[str, Any],
    signal: Signal,
    llm_metadata: Mapping[str, Any],
) -> dict[str, Any]:
    """Return a serializable payload that reflects the refined signal."""
    return {
        **payload,
        "direction": signal.direction.value,
        "confidence": signal.confidence,
        "reason": signal.reason,
        "llm": dict(llm_metadata),
    }
