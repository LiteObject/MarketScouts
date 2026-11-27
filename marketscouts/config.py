from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "agents.yaml"
EXAMPLE_CONFIG_PATH = PROJECT_ROOT / "config" / "agents.example.yaml"
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"

SCOUT_SLUGS: dict[str, str] = {
    "insider_buys": "insider-buys",
    "institutional_holdings": "institutional-holdings",
    "fed_tone": "fed-tone",
    "onchain_whales": "onchain-whales",
    "portfolio_drift": "portfolio-drift",
}


class ConfigError(RuntimeError):
    """Raised when runtime configuration cannot be loaded."""


@dataclass(frozen=True)
class RuntimeConfig:
    config_path: Path
    env_path: Path
    database_path: Path
    log_dir: Path
    model: dict[str, Any]
    sec: dict[str, Any]
    onchain: dict[str, Any]
    consensus: dict[str, Any]
    scouts: dict[str, dict[str, Any]]
    dispatch: dict[str, Any]
    using_example_config: bool
    env_file_exists: bool

    @property
    def enabled_scouts(self) -> list[str]:
        enabled: list[str] = []
        for key in self.scouts:
            if self.scout_enabled(key):
                enabled.append(SCOUT_SLUGS.get(key, key.replace("_", "-")))
        return enabled

    def scout_settings(self, key: str) -> dict[str, Any]:
        return dict(self.scouts.get(key, {}))

    def scout_enabled(self, key: str) -> bool:
        return bool(self.scouts.get(key, {}).get("enabled", False))

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.dispatch.get("telegram_enabled", False))

    @property
    def dry_run(self) -> bool:
        return bool(self.dispatch.get("dry_run", False))


def load_config(
    config_path: str | Path | None = None, env_path: str | Path | None = None
) -> RuntimeConfig:
    load_env_file(Path(env_path) if env_path else DEFAULT_ENV_PATH)
    selected_path, using_example = resolve_config_path(config_path)
    raw_config = read_yaml(selected_path)

    database_path = expand_path(
        raw_config.get("database_path", "~/.marketscouts/state.db")
    )
    log_dir = expand_path(raw_config.get("log_dir", "~/.marketscouts/logs"))

    return RuntimeConfig(
        config_path=selected_path,
        env_path=Path(env_path) if env_path else DEFAULT_ENV_PATH,
        database_path=database_path,
        log_dir=log_dir,
        model=dict(raw_config.get("model", {})),
        sec=dict(raw_config.get("sec", {})),
        onchain=dict(raw_config.get("onchain", {})),
        consensus=dict(raw_config.get("consensus", {})),
        scouts=dict(raw_config.get("scouts", {})),
        dispatch=dict(raw_config.get("dispatch", {})),
        using_example_config=using_example,
        env_file_exists=(Path(env_path) if env_path else DEFAULT_ENV_PATH).exists(),
    )


def resolve_config_path(config_path: str | Path | None = None) -> tuple[Path, bool]:
    if config_path is not None:
        selected_path = Path(config_path)
        if not selected_path.exists():
            raise ConfigError(f"Config file not found: {selected_path}")
        return selected_path, False

    if DEFAULT_CONFIG_PATH.exists():
        return DEFAULT_CONFIG_PATH, False

    if EXAMPLE_CONFIG_PATH.exists():
        return EXAMPLE_CONFIG_PATH, True

    raise ConfigError(
        "No config file found. Create config/agents.yaml from config/agents.example.yaml."
    )


def read_yaml(path: Path) -> dict[str, Any]:
    try:
        import yaml
    except ImportError as exc:
        raise ConfigError(
            "Missing dependency PyYAML. Run: python -m pip install -r requirements.txt"
        ) from exc

    with path.open("r", encoding="utf-8") as file:
        loaded = yaml.safe_load(file) or {}

    if not isinstance(loaded, dict):
        raise ConfigError(f"Config file must contain a YAML mapping: {path}")
    return loaded


def load_env_file(path: Path) -> None:
    if not path.exists():
        return

    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def expand_path(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def resolve_project_path(value: str | Path | None) -> Path | None:
    """Resolve an optional config path relative to the project root."""
    if value is None:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def secret_is_configured(name: str) -> bool:
    return bool(os.environ.get(name))
