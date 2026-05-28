from __future__ import annotations

import argparse
import json
import os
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
        return handle_run(config, args)
    if args.command == "run-all-scouts":
        return handle_run_all_scouts(config, args)
    if args.command == "seed-demo-signals":
        return handle_seed_demo_signals(config, args)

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


def handle_run(config: RuntimeConfig, args: argparse.Namespace) -> int:
    effective_dry_run = bool(args.dry_run or config.dry_run)

    if args.agent == "portfolio-drift":
        from .agents.portfolio_drift import (
            print_portfolio_drift_result,
            run_portfolio_drift,
        )

        result = run_portfolio_drift(
            database_path=config.database_path,
            threshold_pp=float(
                config.scouts.get("portfolio_drift", {}).get("drift_threshold_pp", 5.0)
            ),
            dry_run=effective_dry_run,
        )
        print_portfolio_drift_result(result, as_json=args.json)
        return 0

    if args.agent == "consensus":
        from .agents.consensus import print_consensus_result, run_consensus

        result = run_consensus(
            database_path=config.database_path,
            min_agree=int(config.consensus.get("min_agree", 3)),
            window_days=int(config.consensus.get("window_days", 7)),
            cooldown_hours=int(config.consensus.get("cooldown_hours", 72)),
            dry_run=effective_dry_run,
        )
        print_consensus_result(result, as_json=args.json)
        return 0

    if args.agent == "telegram-dispatch":
        from .agents.telegram_dispatch import (
            print_telegram_dispatch_result,
            run_telegram_dispatch,
        )

        result = run_telegram_dispatch(
            database_path=config.database_path,
            dry_run=effective_dry_run,
            enabled=config.telegram_enabled,
            bot_token=os.environ.get("TELEGRAM_BOT_TOKEN"),
            chat_id=os.environ.get("TELEGRAM_CHAT_ID"),
        )
        print_telegram_dispatch_result(result, as_json=args.json)
        if not effective_dry_run and result["status"] in {
            "missing_credentials",
            "partial_failure",
        }:
            return 1
        return 0

    print(f"Agent '{args.agent}' is not implemented yet.")
    return 2


def handle_run_all_scouts(config: RuntimeConfig, args: argparse.Namespace) -> int:
    effective_dry_run = bool(args.dry_run or config.dry_run)

    from .agents.consensus import print_consensus_result, run_consensus
    from .agents.portfolio_drift import (
        print_portfolio_drift_result,
        run_portfolio_drift,
    )
    from .agents.telegram_dispatch import (
        print_telegram_dispatch_result,
        run_telegram_dispatch,
    )

    portfolio_result = run_portfolio_drift(
        database_path=config.database_path,
        threshold_pp=float(
            config.scouts.get("portfolio_drift", {}).get("drift_threshold_pp", 5.0)
        ),
        dry_run=effective_dry_run,
    )
    consensus_result = run_consensus(
        database_path=config.database_path,
        min_agree=int(config.consensus.get("min_agree", 3)),
        window_days=int(config.consensus.get("window_days", 7)),
        cooldown_hours=int(config.consensus.get("cooldown_hours", 72)),
        dry_run=effective_dry_run,
    )
    telegram_result = run_telegram_dispatch(
        database_path=config.database_path,
        dry_run=effective_dry_run,
        enabled=config.telegram_enabled,
        bot_token=os.environ.get("TELEGRAM_BOT_TOKEN"),
        chat_id=os.environ.get("TELEGRAM_CHAT_ID"),
    )

    if args.json:
        print(
            json.dumps(
                {
                    "agent": "run-all-scouts",
                    "portfolio_drift": portfolio_result,
                    "consensus": consensus_result,
                    "telegram_dispatch": telegram_result,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print_portfolio_drift_result(portfolio_result, as_json=False)
        print_consensus_result(consensus_result, as_json=False)
        print_telegram_dispatch_result(telegram_result, as_json=False)

    if not effective_dry_run and telegram_result["status"] in {
        "missing_credentials",
        "partial_failure",
    }:
        return 1
    return 0


def handle_seed_demo_signals(config: RuntimeConfig, args: argparse.Namespace) -> int:
    from .demo import seed_demo_signals

    result = seed_demo_signals(config.database_path)

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(
            f"Seeded {len(result['seeded_signals'])} demo signals for {result['asset']} ({result['direction']})."
        )
        for signal in result["seeded_signals"]:
            print(
                f"- {signal['scout']} signal {signal['signal_id']} from raw event {signal['raw_event_id']}"
            )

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
