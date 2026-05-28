from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
from typing import Any

from ..config import ConfigError
from ..models import (
    AssetClass,
    Direction,
    PortfolioCurrent,
    PortfolioDriftObservation,
    PortfolioTarget,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
TARGET_PATH = CONFIG_DIR / "portfolio_target.json"
TARGET_EXAMPLE_PATH = CONFIG_DIR / "portfolio_target.example.json"
CURRENT_PATH = CONFIG_DIR / "portfolio_current.json"
CURRENT_EXAMPLE_PATH = CONFIG_DIR / "portfolio_current.example.json"


@dataclass(frozen=True)
class PortfolioInputs:
    target: PortfolioTarget
    current: PortfolioCurrent
    target_path: Path
    current_path: Path
    target_is_example: bool
    current_is_example: bool


def load_portfolio_inputs(
    target_path: Path | None = None, current_path: Path | None = None
) -> PortfolioInputs:
    resolved_target_path, target_is_example = resolve_file(
        target_path or TARGET_PATH, TARGET_EXAMPLE_PATH
    )
    resolved_current_path, current_is_example = resolve_file(
        current_path or CURRENT_PATH, CURRENT_EXAMPLE_PATH
    )

    target = load_portfolio_target(resolved_target_path)
    current = load_portfolio_current(resolved_current_path)
    validate_target_allocation_total(target)
    validate_current_portfolio(current)

    return PortfolioInputs(
        target=target,
        current=current,
        target_path=resolved_target_path,
        current_path=resolved_current_path,
        target_is_example=target_is_example,
        current_is_example=current_is_example,
    )


def load_portfolio_target(path: Path) -> PortfolioTarget:
    return PortfolioTarget(**load_json(path))


def load_portfolio_current(path: Path) -> PortfolioCurrent:
    return PortfolioCurrent(**load_json(path))


def calculate_portfolio_drift(
    target: PortfolioTarget,
    current: PortfolioCurrent,
    threshold_pp: float,
) -> list[PortfolioDriftObservation]:
    target_map = {
        (allocation.asset, allocation.asset_class): allocation
        for allocation in target.allocations
    }
    current_map = {
        (holding.asset, holding.asset_class): holding for holding in current.holdings
    }

    total_current_value = sum(holding.current_value_usd for holding in current.holdings)
    if total_current_value <= 0:
        raise ConfigError("Current portfolio must have a positive total value.")

    observations: list[PortfolioDriftObservation] = []
    all_keys = sorted(
        set(target_map.keys()) | set(current_map.keys()),
        key=lambda item: (item[0], item[1].value),
    )

    for asset, asset_class in all_keys:
        allocation = target_map.get((asset, asset_class))
        holding = current_map.get((asset, asset_class))
        target_percent = allocation.target_percent if allocation else 0.0
        current_value = holding.current_value_usd if holding else 0.0
        current_percent = (current_value / total_current_value) * 100
        drift_percent = target_percent - current_percent

        if abs(drift_percent) < threshold_pp:
            continue

        observations.append(
            PortfolioDriftObservation(
                asset=asset,
                asset_class=asset_class,
                target_percent=round(target_percent, 2),
                current_percent=round(current_percent, 2),
                drift_percent=round(drift_percent, 2),
                direction=(
                    Direction.bullish if drift_percent > 0 else Direction.bearish
                ),
                current_value_usd=round(current_value, 2),
                total_current_value_usd=round(total_current_value, 2),
            )
        )

    observations.sort(
        key=lambda observation: (
            abs(observation.drift_percent),
            observation.asset,
        ),
        reverse=True,
    )
    return observations


def validate_target_allocation_total(target: PortfolioTarget) -> None:
    total_percent = sum(allocation.target_percent for allocation in target.allocations)
    if abs(total_percent - 100.0) > 0.01:
        raise ConfigError(
            f"Portfolio target allocations must sum to 100%, got {total_percent:.2f}%"
        )


def validate_current_portfolio(current: PortfolioCurrent) -> None:
    if not current.holdings:
        raise ConfigError("Portfolio current file must contain at least one holding.")


def resolve_file(primary: Path, example: Path) -> tuple[Path, bool]:
    if primary.exists():
        return primary, False
    if example.exists():
        return example, True
    raise ConfigError(
        f"Missing portfolio file: {primary}. Copy {example.name} into place first."
    )


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file:
        loaded = json.load(file)
    if not isinstance(loaded, dict):
        raise ConfigError(f"Portfolio file must contain a JSON object: {path}")
    return loaded
