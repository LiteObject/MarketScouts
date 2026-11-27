from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from ..config import RuntimeConfig, resolve_project_path
from ..db import (
    finish_agent_run,
    format_datetime,
    insert_raw_event,
    insert_signal,
    start_agent_run,
    utc_now,
)
from ..models import Direction, RawEvent, Signal
from ..sources.portfolio import (
    PortfolioInputs,
    calculate_portfolio_drift,
    load_portfolio_inputs,
)
from .base import Agent
from .llm_refinement import refine_signal_with_llm


def confidence_for_drift(abs_drift_percent: float) -> int:
    if abs_drift_percent >= 20:
        return 5
    if abs_drift_percent >= 15:
        return 4
    if abs_drift_percent >= 8:
        return 3
    return 2


def serialize_observation(observation) -> dict[str, Any]:
    return {
        "asset": observation.asset,
        "asset_class": observation.asset_class.value,
        "target_percent": observation.target_percent,
        "current_percent": observation.current_percent,
        "drift_percent": observation.drift_percent,
        "direction": observation.direction.value,
        "current_value_usd": observation.current_value_usd,
        "total_current_value_usd": observation.total_current_value_usd,
    }


def serialize_signal(
    signal_id: int | None,
    signal: Signal | None,
    llm_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    if signal is None:
        return None

    payload = {
        "id": signal_id,
        "scout": signal.scout,
        "asset": signal.asset,
        "asset_class": signal.asset_class.value,
        "direction": signal.direction.value,
        "confidence": signal.confidence,
        "reason": signal.reason,
        "evidence_ids": list(signal.evidence_ids),
        "created_at": format_datetime(signal.created_at),
    }
    if llm_metadata is not None:
        payload["llm"] = dict(llm_metadata)
    return payload


def persist_portfolio_raw_events(
    database_path: Path,
    inputs: PortfolioInputs,
    observations: list,
    started_at: datetime,
) -> list[dict[str, Any]]:
    target_map = {
        (allocation.asset, allocation.asset_class): allocation
        for allocation in inputs.target.allocations
    }
    current_map = {
        (holding.asset, holding.asset_class): holding
        for holding in inputs.current.holdings
    }
    total_current_value = sum(
        holding.current_value_usd for holding in inputs.current.holdings
    )
    all_keys = sorted(
        set(target_map.keys()) | set(current_map.keys()),
        key=lambda item: (item[0], item[1].value),
    )

    raw_event_groups: list[dict[str, Any]] = []
    selected_keys = {(obs.asset, obs.asset_class) for obs in observations}

    for asset, asset_class in all_keys:
        allocation = target_map.get((asset, asset_class))
        holding = current_map.get((asset, asset_class))
        target_percent = allocation.target_percent if allocation else 0.0
        current_value = holding.current_value_usd if holding else 0.0
        current_percent = (
            (current_value / total_current_value) * 100 if total_current_value else 0.0
        )
        drift_percent = target_percent - current_percent

        target_raw_event = RawEvent(
            source="portfolio-target",
            source_id=f"target-{asset}-{asset_class.value}-{uuid4().hex}",
            asset=asset,
            asset_class=asset_class,
            event_type="target_allocation_snapshot",
            occurred_at=started_at,
            url=str(inputs.target_path),
            payload={
                "asset": asset,
                "asset_class": asset_class.value,
                "target_percent": target_percent,
                "source_path": str(inputs.target_path),
                "using_example_file": inputs.target_is_example,
            },
        )
        current_raw_event = RawEvent(
            source="portfolio-current",
            source_id=f"current-{asset}-{asset_class.value}-{uuid4().hex}",
            asset=asset,
            asset_class=asset_class,
            event_type="current_holding_snapshot",
            occurred_at=started_at,
            url=str(inputs.current_path),
            payload={
                "asset": asset,
                "asset_class": asset_class.value,
                "current_value_usd": current_value,
                "current_percent": round(current_percent, 2),
                "drift_percent": round(drift_percent, 2),
                "source_path": str(inputs.current_path),
                "using_example_file": inputs.current_is_example,
            },
        )

        target_raw_event_id = insert_raw_event(
            database_path, target_raw_event, inserted_at=started_at
        )
        current_raw_event_id = insert_raw_event(
            database_path, current_raw_event, inserted_at=started_at
        )

        raw_event_groups.append(
            {
                "asset": asset,
                "asset_class": asset_class.value,
                "target_raw_event_id": target_raw_event_id,
                "current_raw_event_id": current_raw_event_id,
                "selected_for_signal": (asset, asset_class) in selected_keys,
            }
        )

    return raw_event_groups


def build_signal_reason(observation) -> str:
    if observation.direction == Direction.bullish:
        return f"{observation.asset} is underweight by {abs(observation.drift_percent):.1f} percentage points versus target allocation."
    return f"{observation.asset} is overweight by {abs(observation.drift_percent):.1f} percentage points versus target allocation."


def run_portfolio_drift(
    database_path: Path,
    threshold_pp: float = 5.0,
    dry_run: bool = False,
    now: datetime | None = None,
    target_path: Path | None = None,
    current_path: Path | None = None,
    model_settings: Mapping[str, Any] | None = None,
    use_llm: bool = False,
) -> dict[str, Any]:
    started_at = now or utc_now()
    run_id = start_agent_run(database_path, "portfolio-drift", started_at)

    try:
        inputs = load_portfolio_inputs(target_path, current_path)
        observations = calculate_portfolio_drift(
            inputs.target, inputs.current, threshold_pp
        )
        raw_event_groups: list[dict[str, Any]] = []
        selected_observation = observations[0] if observations else None
        selected_raw_event_ids: list[int] = []
        signal_record: dict[str, Any] | None = None

        if not dry_run:
            raw_event_groups = persist_portfolio_raw_events(
                database_path=database_path,
                inputs=inputs,
                observations=observations,
                started_at=started_at,
            )

        if selected_observation is not None and not dry_run:
            selected_group = next(
                (
                    group
                    for group in raw_event_groups
                    if group["asset"] == selected_observation.asset
                    and group["asset_class"] == selected_observation.asset_class.value
                ),
                None,
            )
            if selected_group is None:
                raise RuntimeError(
                    "Missing raw events for selected portfolio drift observation."
                )

            selected_raw_event_ids = [
                selected_group["target_raw_event_id"],
                selected_group["current_raw_event_id"],
            ]
            signal = Signal(
                scout="portfolio-drift",
                asset=selected_observation.asset,
                asset_class=selected_observation.asset_class,
                direction=selected_observation.direction,
                confidence=confidence_for_drift(
                    abs(selected_observation.drift_percent)
                ),
                reason=build_signal_reason(selected_observation),
                evidence_ids=[str(value) for value in selected_raw_event_ids],
                created_at=started_at,
            )
            signal, llm_metadata = refine_signal_with_llm(
                signal,
                _portfolio_evidence(observations, inputs),
                enabled=use_llm,
                model_settings=model_settings,
            )
            signal_id = insert_signal(database_path, signal)
            signal_record = serialize_signal(signal_id, signal, llm_metadata)

        result: dict[str, Any] = {
            "agent": "portfolio-drift",
            "status": (
                "signal_written"
                if signal_record is not None
                else ("dry_run" if dry_run else "no_signal")
            ),
            "run_id": run_id,
            "started_at": format_datetime(started_at),
            "portfolio_target_path": str(inputs.target_path),
            "portfolio_current_path": str(inputs.current_path),
            "using_example_files": inputs.target_is_example
            or inputs.current_is_example,
            "threshold_pp": threshold_pp,
            "observation_count": len(observations),
            "observations": [
                serialize_observation(observation) for observation in observations
            ],
            "selected_observation": (
                serialize_observation(selected_observation)
                if selected_observation is not None
                else None
            ),
            "raw_event_groups": raw_event_groups,
            "selected_raw_event_ids": selected_raw_event_ids,
            "signal": signal_record,
        }

        finish_agent_run(database_path, run_id, "completed", finished_at=started_at)
        return result
    except Exception as exc:
        finish_agent_run(
            database_path, run_id, "failed", finished_at=started_at, error=str(exc)
        )
        raise


def _portfolio_evidence(observations: list, inputs: PortfolioInputs) -> dict[str, Any]:
    return {
        "scout": "portfolio-drift",
        "target_path": str(inputs.target_path),
        "current_path": str(inputs.current_path),
        "target_allocations": [
            {
                "asset": allocation.asset,
                "asset_class": allocation.asset_class.value,
                "target_percent": allocation.target_percent,
            }
            for allocation in inputs.target.allocations
        ],
        "current_holdings": [
            {
                "asset": holding.asset,
                "asset_class": holding.asset_class.value,
                "current_value_usd": holding.current_value_usd,
            }
            for holding in inputs.current.holdings
        ],
        "observations": [
            serialize_observation(observation) for observation in observations
        ],
    }


def print_portfolio_drift_result(result: dict[str, Any], as_json: bool = False) -> None:
    if as_json:
        import json

        print(json.dumps(result, indent=2, sort_keys=True))
        return

    status = result["status"]
    selected = result.get("selected_observation")

    if status == "signal_written" and result.get("signal"):
        signal = result["signal"]
        print(
            f"Portfolio drift signal created: {signal['direction']} {signal['asset']} ({signal['confidence']}/5)"
        )
        print(signal["reason"])
        print("Evidence ids: " + ", ".join(signal["evidence_ids"]))
        return

    if status == "dry_run" and selected:
        print(
            f"Portfolio drift preview: {selected['direction']} {selected['asset']} ({abs(selected['drift_percent']):.1f}pp)"
        )
        print(
            f"Target {selected['target_percent']:.1f}% vs current {selected['current_percent']:.1f}%"
        )
        return

    if status == "no_signal":
        print("No portfolio drift signal met the threshold.")
        return

    print(f"Portfolio drift status: {status}")


class PortfolioDriftScout(Agent):
    name = "portfolio-drift"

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
        scout_config = self.config.scouts.get("portfolio_drift", {})
        result = run_portfolio_drift(
            database_path=self.config.database_path,
            threshold_pp=float(scout_config.get("drift_threshold_pp", 5.0)),
            dry_run=self.dry_run,
            now=self.now,
            target_path=resolve_project_path(scout_config.get("target_path")),
            current_path=resolve_project_path(scout_config.get("current_path")),
            model_settings=self.config.model,
            use_llm=bool(scout_config.get("use_llm", False)),
        )
        print_portfolio_drift_result(result, as_json=self.as_json)
        return 0
