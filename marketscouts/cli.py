from __future__ import annotations

import argparse
import json
from typing import Any, Sequence

from . import __version__
from .config import ConfigError, RuntimeConfig, load_config, secret_is_configured
from .db import EXPECTED_TABLES, init_db, table_names
from .logging import configure_logging

AGENT_CHOICES = [
    "insider-buys",
    "institutional-holdings",
    "fed-tone",
    "onchain-whales",
    "portfolio-drift",
    "consensus",
    "telegram-dispatch",
]


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 0

    try:
        config = load_config(args.config, args.env_file)
        configure_logging(config.log_dir, args.verbose)
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2

    if args.command == "init-db":
        return handle_init_db(config, args.json)
    if args.command == "status":
        return handle_status(config, args.json)
    if args.command == "run":
        print(f"Agent '{args.agent}' is not implemented yet.")
        return 2
    if args.command == "run-all-scouts":
        print("Scout execution is not implemented yet.")
        return 2
    if args.command == "seed-demo-signals":
        print("Demo signal seeding is not implemented yet.")
        return 2

    parser.print_help()
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="marketscouts")
    parser.add_argument(
        "--version", action="version", version=f"MarketScouts {__version__}"
    )
    subparsers = parser.add_subparsers(dest="command")

    init_parser = subparsers.add_parser(
        "init-db", help="Create or update the SQLite schema."
    )
    add_common_options(init_parser)

    status_parser = subparsers.add_parser(
        "status", help="Print runtime configuration status."
    )
    add_common_options(status_parser)

    run_parser = subparsers.add_parser("run", help="Run one agent once.")
    run_parser.add_argument("agent", choices=AGENT_CHOICES)
    add_common_options(run_parser)
    run_parser.add_argument(
        "--dry-run", action="store_true", help="Do not write signals or send alerts."
    )
    run_parser.add_argument("--since", help="Override lookback start as YYYY-MM-DD.")

    run_all_parser = subparsers.add_parser(
        "run-all-scouts", help="Run all scout agents once."
    )
    add_common_options(run_all_parser)
    run_all_parser.add_argument(
        "--dry-run", action="store_true", help="Do not write signals."
    )

    seed_parser = subparsers.add_parser(
        "seed-demo-signals", help="Insert local demo signals."
    )
    add_common_options(seed_parser)

    return parser


def add_common_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", help="Path to config/agents.yaml.")
    parser.add_argument("--env-file", help="Path to .env file.")
    parser.add_argument(
        "--json", action="store_true", help="Print structured JSON output."
    )
    parser.add_argument("--verbose", action="store_true", help="Include debug logging.")


def handle_init_db(config: RuntimeConfig, as_json: bool) -> int:
    init_db(config.database_path)
    tables = sorted(table_names(config.database_path) & EXPECTED_TABLES)
    payload = {
        "database_path": str(config.database_path),
        "created_tables": tables,
        "ok": EXPECTED_TABLES.issubset(set(tables)),
    }
    emit(payload, as_json)
    return 0 if payload["ok"] else 1


def handle_status(config: RuntimeConfig, as_json: bool) -> int:
    existing_tables = table_names(config.database_path)
    payload: dict[str, Any] = {
        "version": __version__,
        "config_path": str(config.config_path),
        "using_example_config": config.using_example_config,
        "env_path": str(config.env_path),
        "env_file_exists": config.env_file_exists,
        "database_path": str(config.database_path),
        "database_initialized": EXPECTED_TABLES.issubset(existing_tables),
        "log_dir": str(config.log_dir),
        "enabled_scouts": config.enabled_scouts,
        "dispatch": {
            "telegram_enabled": config.telegram_enabled,
            "dry_run": config.dry_run,
            "telegram_bot_token_configured": secret_is_configured("TELEGRAM_BOT_TOKEN"),
            "telegram_chat_id_configured": secret_is_configured("TELEGRAM_CHAT_ID"),
        },
    }
    emit(payload, as_json)
    return 0


def emit(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return

    if "created_tables" in payload:
        print(f"Database: {payload['database_path']}")
        print("Tables: " + ", ".join(payload["created_tables"]))
        return

    print(f"MarketScouts {payload['version']}")
    print(f"Config: {payload['config_path']}")
    if payload["using_example_config"]:
        print(
            "Config note: using config/agents.example.yaml; copy it to config/agents.yaml for local settings."
        )
    print(
        f"Env file: {payload['env_path']} ({'found' if payload['env_file_exists'] else 'missing'})"
    )
    print(
        f"Database: {payload['database_path']} ({'initialized' if payload['database_initialized'] else 'not initialized'})"
    )
    print(f"Log dir: {payload['log_dir']}")
    print("Enabled scouts: " + ", ".join(payload["enabled_scouts"]))
    print(f"Telegram enabled: {payload['dispatch']['telegram_enabled']}")
    print(f"Dry run: {payload['dispatch']['dry_run']}")
    print(
        f"Telegram bot token configured: {payload['dispatch']['telegram_bot_token_configured']}"
    )
    print(
        f"Telegram chat id configured: {payload['dispatch']['telegram_chat_id_configured']}"
    )
