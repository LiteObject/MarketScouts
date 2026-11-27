from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..config import RuntimeConfig
from ..db import (
    finish_agent_run,
    format_datetime,
    insert_raw_event,
    insert_signal,
    start_agent_run,
    utc_now,
)
from ..models import AssetClass, Direction, RawEvent, Signal
from ..sources.federal_reserve import (
    FedSpeech,
    classify_fed_tone,
    fetch_recent_fed_speeches,
)
from .base import Agent
from .llm_refinement import apply_llm_result_to_payload, refine_signal_with_llm

FED_POLICY_ASSET = "FED_POLICY"


def run_fed_tone(
    database_path: Path,
    lookback_days: int = 7,
    user_agent: str = "MarketScouts contact@example.com",
    dry_run: bool = False,
    speeches: Sequence[FedSpeech] | None = None,
    now: datetime | None = None,
    model_settings: Mapping[str, Any] | None = None,
    use_llm: bool = False,
) -> dict[str, Any]:
    started_at = now or utc_now()
    run_id = start_agent_run(database_path, "fed-tone", started_at)

    try:
        speeches_to_process = (
            list(speeches)
            if speeches is not None
            else fetch_recent_fed_speeches(
                lookback_days=lookback_days,
                user_agent=user_agent,
            )
        )
        speech_summaries: list[dict[str, Any]] = []
        raw_event_rows: dict[str, int] = {}

        for speech in speeches_to_process:
            direction, confidence, excerpt = classify_fed_tone(speech.body_text)
            summary = {
                "title": speech.title,
                "speaker": speech.speaker,
                "published_at": format_datetime(speech.published_at),
                "url": speech.url,
                "direction": direction.value,
                "confidence": confidence,
                "excerpt": excerpt,
            }
            speech_summaries.append(summary)

            if not dry_run:
                raw_event = _speech_to_raw_event(speech, direction, confidence, excerpt)
                raw_event_row_id = insert_raw_event(
                    database_path, raw_event, inserted_at=started_at
                )
                raw_event_rows[speech.url] = raw_event_row_id

        selected_signal: dict[str, Any] | None = None
        aggregated_direction, aggregated_confidence, aggregated_reason = (
            _aggregate_fed_signal(
                speech_summaries,
            )
        )

        if aggregated_direction is not None:
            signal, signal_payload = _build_fed_signal(
                direction=aggregated_direction,
                confidence=aggregated_confidence,
                reason=aggregated_reason,
                speeches=speeches_to_process,
                raw_event_rows=raw_event_rows,
                started_at=started_at,
            )
            signal, llm_metadata = refine_signal_with_llm(
                signal,
                _fed_evidence(speeches_to_process, speech_summaries),
                enabled=use_llm,
                model_settings=model_settings,
                prompt_name="fed_classification",
            )
            signal_payload = apply_llm_result_to_payload(
                signal_payload, signal, llm_metadata
            )
            if not dry_run:
                signal_id = insert_signal(database_path, signal)
                selected_signal = {**signal_payload, "id": signal_id}
            else:
                selected_signal = {**signal_payload, "id": None}

        result: dict[str, Any] = {
            "agent": "fed-tone",
            "status": (
                "signal_written"
                if selected_signal is not None and not dry_run
                else ("dry_run" if dry_run else "no_signal")
            ),
            "run_id": run_id,
            "started_at": format_datetime(started_at),
            "speech_count": len(speeches_to_process),
            "speech_summaries": speech_summaries,
            "selected_signal": selected_signal,
            "raw_event_count": len(raw_event_rows),
        }

        finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
        return result
    except Exception as exc:
        finish_agent_run(
            database_path, run_id, "failed", finished_at=started_at, error=str(exc)
        )
        raise


def print_fed_tone_result(result: dict[str, Any], as_json: bool = False) -> None:
    if as_json:
        import json

        print(json.dumps(result, indent=2, sort_keys=True))
        return

    status = result["status"]
    if status == "signal_written" and result.get("selected_signal"):
        signal = result["selected_signal"]
        print(
            f"Fed tone signal created: {signal['direction']} {signal['asset']} ({signal['confidence']}/5)"
        )
        print(signal["reason"])
        print(
            "Evidence ids: "
            + ", ".join(str(evidence_id) for evidence_id in signal["evidence_ids"])
        )
    elif status == "dry_run" and result.get("selected_signal"):
        signal = result["selected_signal"]
        print(
            f"Fed tone preview: {signal['direction']} {signal['asset']} ({signal['confidence']}/5)"
        )
        print(signal["reason"])
    else:
        print("No directional Fed tone signal was produced.")


class FedToneScout(Agent):
    name = "fed-tone"

    def __init__(
        self,
        config: RuntimeConfig,
        dry_run: bool = False,
        as_json: bool = False,
        now: datetime | None = None,
    ) -> None:
        self.config = config
        self.dry_run = dry_run
        self.as_json = as_json
        self.now = now

    def run(self) -> int:
        scout_config = self.config.scouts.get("fed_tone", {})
        result = run_fed_tone(
            database_path=self.config.database_path,
            lookback_days=int(scout_config.get("lookback_days", 7)),
            user_agent=str(
                self.config.sec.get("user_agent", "MarketScouts contact@example.com")
            ),
            dry_run=self.dry_run,
            now=self.now,
            model_settings=self.config.model,
            use_llm=bool(scout_config.get("use_llm", False)),
        )
        print_fed_tone_result(result, as_json=self.as_json)
        return 0


def _fed_evidence(
    speeches: Sequence[FedSpeech], speech_summaries: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "scout": "fed-tone",
        "asset": FED_POLICY_ASSET,
        "asset_class": AssetClass.macro.value,
        "speech_count": len(speech_summaries),
        "speeches": [
            {
                "title": speech.title,
                "speaker": speech.speaker,
                "published_at": format_datetime(speech.published_at),
                "body_preview": speech.body_text[:1500],
                "deterministic_tone": summary["direction"],
                "deterministic_excerpt": summary["excerpt"],
            }
            for speech, summary in list(zip(speeches, speech_summaries))[:5]
        ],
    }


def _speech_to_raw_event(
    speech: FedSpeech,
    direction: Direction,
    confidence: int,
    excerpt: str,
) -> RawEvent:
    return RawEvent(
        source="federal_reserve",
        source_id=speech.url,
        asset=FED_POLICY_ASSET,
        asset_class=AssetClass.macro,
        event_type="fed_speech",
        occurred_at=speech.published_at,
        url=speech.url,
        payload={
            "title": speech.title,
            "speaker": speech.speaker,
            "tone": direction.value,
            "confidence": confidence,
            "excerpt": excerpt,
        },
    )


def _aggregate_fed_signal(
    speech_summaries: list[dict[str, Any]],
) -> tuple[Direction | None, int, str]:
    if not speech_summaries:
        return None, 0, ""

    weighted_score = 0
    strongest_summary: dict[str, Any] | None = None

    for summary in speech_summaries:
        direction = Direction(summary["direction"])
        confidence = int(summary["confidence"])
        if direction == Direction.bullish:
            weighted_score += confidence
        elif direction == Direction.bearish:
            weighted_score -= confidence

        if strongest_summary is None:
            strongest_summary = summary
        else:
            strongest_confidence = int(strongest_summary["confidence"])
            if confidence > strongest_confidence:
                strongest_summary = summary

    if weighted_score > 0:
        direction = Direction.bullish
    elif weighted_score < 0:
        direction = Direction.bearish
    else:
        return None, 0, ""

    confidence = min(5, 2 + abs(weighted_score))
    strongest = (
        strongest_summary if strongest_summary is not None else speech_summaries[0]
    )
    reason = (
        f"Fed speech tone skewed {direction.value.lower()} across {len(speech_summaries)} speech(es). "
        f"Most useful excerpt from {strongest['speaker']} on {strongest['title']}: {strongest['excerpt']}"
    )
    return direction, confidence, reason


def _build_fed_signal(
    *,
    direction: Direction,
    confidence: int,
    reason: str,
    speeches: Sequence[FedSpeech],
    raw_event_rows: dict[str, int],
    started_at: datetime,
) -> tuple[Signal, dict[str, Any]]:
    evidence_ids = [
        str(raw_event_rows[speech.url])
        for speech in speeches
        if speech.url in raw_event_rows
    ]
    signal = Signal(
        scout="fed-tone",
        asset=FED_POLICY_ASSET,
        asset_class=AssetClass.macro,
        direction=direction,
        confidence=confidence,
        reason=reason,
        evidence_ids=evidence_ids,
        created_at=started_at,
    )
    payload = {
        "asset": FED_POLICY_ASSET,
        "asset_class": AssetClass.macro.value,
        "direction": direction.value,
        "confidence": confidence,
        "reason": reason,
        "evidence_ids": evidence_ids,
    }
    return signal, payload
