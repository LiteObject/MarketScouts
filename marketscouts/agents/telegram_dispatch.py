from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
import os

from ..config import ConfigError, RuntimeConfig
from ..db import (
    DispatchAttempt,
    StoredConsensusEvent,
    StoredRawEvent,
    StoredSignal,
    finish_agent_run,
    format_datetime,
    insert_dispatch_attempt,
    mark_consensus_dispatched,
    read_pending_consensus,
    read_raw_events_by_ids,
    read_signals_by_ids,
    start_agent_run,
    utc_now,
)
from .base import Agent


def _trim_message(message: str, max_length: int = 3900) -> str:
    if len(message) <= max_length:
        return message
    return message[: max_length - 24].rstrip() + "\n... truncated ..."


def build_telegram_message(
    consensus: StoredConsensusEvent,
    signals: list[StoredSignal],
    raw_events: list[StoredRawEvent],
) -> str:
    lines = [
        f"[MarketScouts] Consensus signal: {consensus.direction.value} {consensus.asset}",
        "",
        f"Asset: {consensus.asset} ({consensus.asset_class.value})",
        f"Direction: {consensus.direction.value}",
        "Scouts: " + ", ".join(consensus.scout_names),
    ]

    if consensus.signal_ids:
        lines.append(
            "Signal IDs: "
            + ", ".join(str(signal_id) for signal_id in consensus.signal_ids)
        )

    if signals:
        lines.append("")
        lines.append("Signals:")
        for signal in signals[:5]:
            lines.append(
                f"- {signal.id}: {signal.scout} {signal.direction.value} ({signal.confidence}/5)"
            )

    if consensus.reasons:
        lines.append("")
        lines.append("Reasons:")
        for reason in consensus.reasons[:5]:
            lines.append(f"- {reason}")

    if raw_events:
        lines.append("")
        lines.append("Evidence:")
        for raw_event in raw_events[:6]:
            source_link = raw_event.url or raw_event.source_id
            lines.append(f"- {raw_event.id}: {raw_event.source} -> {source_link}")

    lines.append("")
    lines.append("Informational alert only. No trade instructions.")
    return _trim_message("\n".join(lines))


def send_telegram_message(bot_token: str, chat_id: str, message: str) -> None:
    try:
        import httpx
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise ConfigError(
            "Missing dependency httpx. Run: python -m pip install -r requirements.txt"
        ) from exc

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    response = httpx.post(
        url,
        json={
            "chat_id": chat_id,
            "text": message,
            "disable_web_page_preview": True,
        },
        timeout=20,
    )
    try:
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok", False):
            raise ConfigError(f"Telegram API returned an error: {payload}")
    except ConfigError:
        raise
    except Exception as exc:
        raise ConfigError(f"Telegram delivery failed: {exc}") from exc


def serialize_attempt(
    consensus_id: int,
    status: str,
    message: str,
    dispatched: bool,
    error: str | None = None,
    dispatch_log_id: int | None = None,
) -> dict[str, Any]:
    return {
        "consensus_id": consensus_id,
        "status": status,
        "message": message,
        "dispatched": dispatched,
        "dispatch_log_id": dispatch_log_id,
        "error": error,
    }


def run_telegram_dispatch(
    database_path: Path,
    dry_run: bool = False,
    enabled: bool = True,
    bot_token: str | None = None,
    chat_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    started_at = now or utc_now()
    run_id = start_agent_run(database_path, "telegram-dispatch", started_at)

    try:
        pending_consensus = read_pending_consensus(database_path)
        attempts: list[dict[str, Any]] = []

        if not pending_consensus:
            result = {
                "agent": "telegram-dispatch",
                "status": "idle",
                "run_id": run_id,
                "started_at": format_datetime(started_at),
                "attempts": [],
                "dispatched_consensus_ids": [],
            }
            finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
            return result

        if not dry_run and not enabled:
            result = {
                "agent": "telegram-dispatch",
                "status": "disabled",
                "run_id": run_id,
                "started_at": format_datetime(started_at),
                "attempts": [],
                "dispatched_consensus_ids": [],
            }
            finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
            return result

        if not dry_run and (not bot_token or not chat_id):
            missing_error = (
                "Telegram bot token and chat id are required unless dry_run is enabled."
            )
            for consensus in pending_consensus:
                signals = read_signals_by_ids(database_path, consensus.signal_ids)
                raw_event_ids = [
                    int(raw_event_id)
                    for signal in signals
                    for raw_event_id in signal.evidence_ids
                ]
                raw_events = read_raw_events_by_ids(database_path, raw_event_ids)
                message = build_telegram_message(consensus, signals, raw_events)
                dispatch_log_id = insert_dispatch_attempt(
                    database_path,
                    DispatchAttempt(
                        consensus_id=consensus.id,
                        channel="telegram",
                        status="failed",
                        attempted_at=started_at,
                        error=missing_error,
                    ),
                    attempted_at=started_at,
                )
                attempts.append(
                    serialize_attempt(
                        consensus_id=consensus.id,
                        status="failed",
                        message=message,
                        dispatched=False,
                        error=missing_error,
                        dispatch_log_id=dispatch_log_id,
                    )
                )

            result = {
                "agent": "telegram-dispatch",
                "status": "missing_credentials",
                "run_id": run_id,
                "started_at": format_datetime(started_at),
                "attempts": attempts,
                "dispatched_consensus_ids": [],
                "error": missing_error,
            }
            finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
            return result

        dispatched_consensus_ids: list[int] = []
        encountered_failure = False

        for consensus in pending_consensus:
            signals = read_signals_by_ids(database_path, consensus.signal_ids)
            raw_event_ids = [
                int(raw_event_id)
                for signal in signals
                for raw_event_id in signal.evidence_ids
            ]
            raw_events = read_raw_events_by_ids(database_path, raw_event_ids)
            message = build_telegram_message(consensus, signals, raw_events)

            if dry_run:
                dispatch_log_id = insert_dispatch_attempt(
                    database_path,
                    DispatchAttempt(
                        consensus_id=consensus.id,
                        channel="telegram",
                        status="dry_run",
                        attempted_at=started_at,
                        error=None,
                    ),
                    attempted_at=started_at,
                )
                attempts.append(
                    serialize_attempt(
                        consensus_id=consensus.id,
                        status="dry_run",
                        message=message,
                        dispatched=False,
                        dispatch_log_id=dispatch_log_id,
                    )
                )
                continue

            try:
                send_telegram_message(bot_token or "", chat_id or "", message)
                dispatch_log_id = insert_dispatch_attempt(
                    database_path,
                    DispatchAttempt(
                        consensus_id=consensus.id,
                        channel="telegram",
                        status="sent",
                        attempted_at=started_at,
                        error=None,
                    ),
                    attempted_at=started_at,
                )
                mark_consensus_dispatched(database_path, consensus.id)
                dispatched_consensus_ids.append(consensus.id)
                attempts.append(
                    serialize_attempt(
                        consensus_id=consensus.id,
                        status="sent",
                        message=message,
                        dispatched=True,
                        dispatch_log_id=dispatch_log_id,
                    )
                )
            except ConfigError as exc:
                encountered_failure = True
                error_text = str(exc)
                dispatch_log_id = insert_dispatch_attempt(
                    database_path,
                    DispatchAttempt(
                        consensus_id=consensus.id,
                        channel="telegram",
                        status="failed",
                        attempted_at=started_at,
                        error=error_text,
                    ),
                    attempted_at=started_at,
                )
                attempts.append(
                    serialize_attempt(
                        consensus_id=consensus.id,
                        status="failed",
                        message=message,
                        dispatched=False,
                        error=error_text,
                        dispatch_log_id=dispatch_log_id,
                    )
                )

        result = {
            "agent": "telegram-dispatch",
            "status": (
                "dry_run"
                if dry_run
                else ("partial_failure" if encountered_failure else "sent")
            ),
            "run_id": run_id,
            "started_at": format_datetime(started_at),
            "attempts": attempts,
            "dispatched_consensus_ids": dispatched_consensus_ids,
        }
        finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
        return result
    except Exception as exc:
        finish_agent_run(
            database_path, run_id, "failed", finished_at=started_at, error=str(exc)
        )
        raise


def print_telegram_dispatch_result(
    result: dict[str, Any], as_json: bool = False
) -> None:
    if as_json:
        import json

        print(json.dumps(result, indent=2, sort_keys=True))
        return

    status = result["status"]
    if status == "idle":
        print("No pending Telegram consensus events.")
        return

    for attempt in result.get("attempts", []):
        if status == "dry_run":
            print("")
            print(attempt["message"])
            print("")
            print(f"Dry-run preview for consensus {attempt['consensus_id']}")
        elif attempt["status"] == "sent":
            print(f"Telegram alert sent for consensus {attempt['consensus_id']}")
        else:
            print(
                f"Telegram alert failed for consensus {attempt['consensus_id']}: {attempt.get('error', 'unknown error')}"
            )


class TelegramDispatcher(Agent):
    name = "telegram-dispatch"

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
        result = run_telegram_dispatch(
            database_path=self.config.database_path,
            dry_run=self.dry_run,
            enabled=self.config.telegram_enabled,
            bot_token=os.environ.get("TELEGRAM_BOT_TOKEN"),
            chat_id=os.environ.get("TELEGRAM_CHAT_ID"),
            now=self.now,
        )
        print_telegram_dispatch_result(result, as_json=self.as_json)
        if not self.dry_run and result["status"] in {
            "missing_credentials",
            "partial_failure",
        }:
            return 1
        return 0
