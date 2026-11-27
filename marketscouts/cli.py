from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from shutil import copyfile
from typing import Any, Callable, Sequence

from . import __version__
from .config import (
    ConfigError,
    PROJECT_ROOT,
    RuntimeConfig,
    load_config,
    resolve_project_path,
    secret_is_configured,
)
from .db import EXPECTED_TABLES, init_db, table_names, utc_now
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

SETUP_FILE_SPECS: list[tuple[Path, Path]] = [
    (Path(".env.example"), Path(".env")),
    (Path("config/agents.example.yaml"), Path("config/agents.yaml")),
    (
        Path("config/portfolio_target.example.json"),
        Path("config/portfolio_target.json"),
    ),
    (
        Path("config/portfolio_current.example.json"),
        Path("config/portfolio_current.json"),
    ),
]


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 0

    if args.command == "setup":
        return handle_setup(args)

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
    if args.command == "smoke-test":
        return handle_smoke_test(config, args)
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

    setup_parser = subparsers.add_parser(
        "setup",
        help="Create local config files from templates without overwriting existing files.",
    )
    setup_parser.add_argument(
        "--project-root",
        default=str(PROJECT_ROOT),
        help="Target project root that receives the generated files.",
    )
    setup_parser.add_argument(
        "--template-root",
        default=str(PROJECT_ROOT),
        help="Template project root that provides the example files.",
    )
    setup_parser.add_argument(
        "--json", action="store_true", help="Print structured JSON output."
    )

    run_parser = subparsers.add_parser("run", help="Run one agent once.")
    run_parser.add_argument("agent", choices=AGENT_CHOICES)
    add_common_options(run_parser)
    run_parser.add_argument(
        "--dry-run", action="store_true", help="Do not write signals or send alerts."
    )
    run_parser.add_argument("--since", help="Override lookback start as YYYY-MM-DD.")

    smoke_test_parser = subparsers.add_parser(
        "smoke-test",
        help="Run the local deterministic setup and alert loop without live Telegram delivery.",
    )
    add_common_options(smoke_test_parser)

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
        "model": {
            "provider": config.model.get("provider", "deepseek"),
            "default": config.model.get("default"),
            "fast": config.model.get("fast"),
            "use_llm_scouts": [
                slug
                for key, slug in (
                    ("insider_buys", "insider-buys"),
                    ("institutional_holdings", "institutional-holdings"),
                    ("fed_tone", "fed-tone"),
                    ("onchain_whales", "onchain-whales"),
                    ("portfolio_drift", "portfolio-drift"),
                )
                if config.scouts.get(key, {}).get("use_llm", False)
            ],
        },
        "dispatch": {
            "telegram_enabled": config.telegram_enabled,
            "dry_run": config.dry_run,
            "telegram_bot_token_configured": secret_is_configured("TELEGRAM_BOT_TOKEN"),
            "telegram_chat_id_configured": secret_is_configured("TELEGRAM_CHAT_ID"),
        },
    }
    emit(payload, as_json)
    return 0


def handle_setup(args: argparse.Namespace) -> int:
    template_root = Path(args.template_root).expanduser().resolve()
    project_root = Path(args.project_root).expanduser().resolve()
    payload = setup_project_files(
        template_root=template_root, project_root=project_root
    )
    emit_setup(payload, args.json)
    return 0 if payload["ok"] else 1


def handle_run(config: RuntimeConfig, args: argparse.Namespace) -> int:
    effective_dry_run = bool(args.dry_run or config.dry_run)

    if args.agent == "portfolio-drift":
        from .agents.portfolio_drift import (
            print_portfolio_drift_result,
            run_portfolio_drift,
        )

        scout_config = config.scouts.get("portfolio_drift", {})
        result = run_portfolio_drift(
            database_path=config.database_path,
            threshold_pp=float(scout_config.get("drift_threshold_pp", 5.0)),
            dry_run=effective_dry_run,
            target_path=resolve_project_path(scout_config.get("target_path")),
            current_path=resolve_project_path(scout_config.get("current_path")),
            model_settings=config.model,
            use_llm=bool(scout_config.get("use_llm", False)),
        )
        print_portfolio_drift_result(result, as_json=args.json)
        return 0

    if args.agent == "insider-buys":
        from .agents.insider_buys import print_insider_buys_result, run_insider_buys

        scout_config = config.scouts.get("insider_buys", {})
        result = run_insider_buys(
            database_path=config.database_path,
            min_buy_usd=float(scout_config.get("min_buy_usd", 100_000)),
            user_agent=str(
                config.sec.get("user_agent", "MarketScouts contact@example.com")
            ),
            dry_run=effective_dry_run,
            model_settings=config.model,
            use_llm=bool(scout_config.get("use_llm", False)),
        )
        print_insider_buys_result(result, as_json=args.json)
        return 0

    if args.agent == "institutional-holdings":
        from .agents.institutional_holdings import (
            print_institutional_holdings_result,
            run_institutional_holdings,
        )

        scout_config = config.scouts.get("institutional_holdings", {})
        result = run_institutional_holdings(
            database_path=config.database_path,
            min_change_usd=float(scout_config.get("min_change_usd", 50_000_000)),
            user_agent=str(
                config.sec.get("user_agent", "MarketScouts contact@example.com")
            ),
            dry_run=effective_dry_run,
            model_settings=config.model,
            use_llm=bool(scout_config.get("use_llm", False)),
        )
        print_institutional_holdings_result(result, as_json=args.json)
        return 0

    if args.agent == "fed-tone":
        from .agents.fed_tone import print_fed_tone_result, run_fed_tone

        scout_config = config.scouts.get("fed_tone", {})
        result = run_fed_tone(
            database_path=config.database_path,
            lookback_days=int(scout_config.get("lookback_days", 7)),
            user_agent=str(
                config.sec.get("user_agent", "MarketScouts contact@example.com")
            ),
            dry_run=effective_dry_run,
            model_settings=config.model,
            use_llm=bool(scout_config.get("use_llm", False)),
        )
        print_fed_tone_result(result, as_json=args.json)
        return 0

    if args.agent == "onchain-whales":
        from .agents.onchain_whales import (
            print_onchain_whales_result,
            run_onchain_whales,
        )

        scout_config = config.scouts.get("onchain_whales", {})
        result = run_onchain_whales(
            database_path=config.database_path,
            api_key=config.onchain.get("api_key")
            or os.environ.get("ONCHAIN_API_KEY")
            or os.environ.get("WHALE_ALERT_API_KEY"),
            dry_run=effective_dry_run,
            lookback_hours=int(scout_config.get("lookback_hours", 24)),
            min_transfer_usd=float(scout_config.get("min_transfer_usd", 1_000_000)),
            model_settings=config.model,
            use_llm=bool(scout_config.get("use_llm", False)),
        )
        print_onchain_whales_result(result, as_json=args.json)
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


def handle_smoke_test(config: RuntimeConfig, args: argparse.Namespace) -> int:
    from .agents.consensus import run_consensus
    from .agents.portfolio_drift import (
        print_portfolio_drift_result,
        run_portfolio_drift,
    )
    from .agents.telegram_dispatch import (
        print_telegram_dispatch_result,
        run_telegram_dispatch,
    )
    from .demo import seed_demo_signals

    smoke_started_at = utc_now()
    init_db(config.database_path)
    seed_result = seed_demo_signals(config.database_path, now=smoke_started_at)
    portfolio_result = run_portfolio_drift(
        database_path=config.database_path,
        threshold_pp=float(
            config.scouts.get("portfolio_drift", {}).get("drift_threshold_pp", 5.0)
        ),
        dry_run=False,
        now=smoke_started_at,
        use_llm=False,
    )
    consensus_result = run_consensus(
        database_path=config.database_path,
        min_agree=int(config.consensus.get("min_agree", 3)),
        window_days=int(config.consensus.get("window_days", 7)),
        cooldown_hours=0,
        dry_run=False,
        now=smoke_started_at,
    )
    telegram_result = run_telegram_dispatch(
        database_path=config.database_path,
        dry_run=True,
        enabled=config.telegram_enabled,
        bot_token=os.environ.get("TELEGRAM_BOT_TOKEN"),
        chat_id=os.environ.get("TELEGRAM_CHAT_ID"),
        now=smoke_started_at,
    )

    ok = (
        seed_result["status"] == "seeded"
        and portfolio_result["status"] == "signal_written"
        and consensus_result["status"] == "consensus_created"
        and telegram_result["status"] == "dry_run"
    )

    payload: dict[str, Any] = {
        "agent": "smoke-test",
        "status": "passed" if ok else "failed",
        "ok": ok,
        "database_path": str(config.database_path),
        "seed_demo_signals": seed_result,
        "portfolio_drift": portfolio_result,
        "consensus": consensus_result,
        "telegram_dispatch": telegram_result,
    }

    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print("Smoke test: " + ("passed" if ok else "failed"))
        print(f"Database: {payload['database_path']}")
        print(
            f"Seed demo signals: {seed_result['status']} ({len(seed_result['seeded_signals'])} signal(s))"
        )
        print_portfolio_drift_result(portfolio_result, as_json=False)
        print(
            f"Consensus: {consensus_result['status']} ({consensus_result['created_count']} group(s))"
        )
        print_telegram_dispatch_result(telegram_result, as_json=False)

    return 0 if ok else 1


def handle_run_all_scouts(config: RuntimeConfig, args: argparse.Namespace) -> int:
    effective_dry_run = bool(args.dry_run or config.dry_run)

    from .agents.consensus import print_consensus_result, run_consensus
    from .agents.fed_tone import print_fed_tone_result, run_fed_tone
    from .agents.insider_buys import print_insider_buys_result, run_insider_buys
    from .agents.institutional_holdings import (
        print_institutional_holdings_result,
        run_institutional_holdings,
    )
    from .agents.portfolio_drift import (
        print_portfolio_drift_result,
        run_portfolio_drift,
    )
    from .agents.onchain_whales import print_onchain_whales_result, run_onchain_whales
    from .agents.telegram_dispatch import (
        print_telegram_dispatch_result,
        run_telegram_dispatch,
    )

    def disabled(agent: str) -> dict[str, Any]:
        return {"agent": agent, "status": "disabled"}

    portfolio_config = config.scout_settings("portfolio_drift")
    if config.scout_enabled("portfolio_drift"):
        portfolio_result = run_portfolio_drift(
            database_path=config.database_path,
            threshold_pp=float(portfolio_config.get("drift_threshold_pp", 5.0)),
            dry_run=effective_dry_run,
            target_path=resolve_project_path(portfolio_config.get("target_path")),
            current_path=resolve_project_path(portfolio_config.get("current_path")),
            model_settings=config.model,
            use_llm=bool(portfolio_config.get("use_llm", False)),
        )
    else:
        portfolio_result = disabled("portfolio-drift")

    insider_config = config.scout_settings("insider_buys")
    if config.scout_enabled("insider_buys"):
        insider_result = run_insider_buys(
            database_path=config.database_path,
            min_buy_usd=float(insider_config.get("min_buy_usd", 100_000)),
            user_agent=str(
                config.sec.get("user_agent", "MarketScouts contact@example.com")
            ),
            dry_run=effective_dry_run,
            model_settings=config.model,
            use_llm=bool(insider_config.get("use_llm", False)),
        )
    else:
        insider_result = disabled("insider-buys")

    institutional_config = config.scout_settings("institutional_holdings")
    if config.scout_enabled("institutional_holdings"):
        institutional_result = run_institutional_holdings(
            database_path=config.database_path,
            min_change_usd=float(
                institutional_config.get("min_change_usd", 50_000_000)
            ),
            user_agent=str(
                config.sec.get("user_agent", "MarketScouts contact@example.com")
            ),
            dry_run=effective_dry_run,
            model_settings=config.model,
            use_llm=bool(institutional_config.get("use_llm", False)),
        )
    else:
        institutional_result = disabled("institutional-holdings")

    fed_config = config.scout_settings("fed_tone")
    if config.scout_enabled("fed_tone"):
        fed_result = run_fed_tone(
            database_path=config.database_path,
            lookback_days=int(fed_config.get("lookback_days", 7)),
            user_agent=str(
                config.sec.get("user_agent", "MarketScouts contact@example.com")
            ),
            dry_run=effective_dry_run,
            model_settings=config.model,
            use_llm=bool(fed_config.get("use_llm", False)),
        )
    else:
        fed_result = disabled("fed-tone")

    onchain_config = config.scout_settings("onchain_whales")
    if config.scout_enabled("onchain_whales"):
        onchain_result = run_onchain_whales(
            database_path=config.database_path,
            api_key=config.onchain.get("api_key")
            or os.environ.get("ONCHAIN_API_KEY")
            or os.environ.get("WHALE_ALERT_API_KEY"),
            dry_run=effective_dry_run,
            lookback_hours=int(onchain_config.get("lookback_hours", 24)),
            min_transfer_usd=float(onchain_config.get("min_transfer_usd", 1_000_000)),
            model_settings=config.model,
            use_llm=bool(onchain_config.get("use_llm", False)),
        )
    else:
        onchain_result = disabled("onchain-whales")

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
                    "insider_buys": insider_result,
                    "institutional_holdings": institutional_result,
                    "fed_tone": fed_result,
                    "onchain_whales": onchain_result,
                    "consensus": consensus_result,
                    "telegram_dispatch": telegram_result,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print_scout_result(
            portfolio_result, "Portfolio drift", print_portfolio_drift_result
        )
        print_scout_result(insider_result, "Insider buys", print_insider_buys_result)
        print_scout_result(
            institutional_result,
            "Institutional holdings",
            print_institutional_holdings_result,
        )
        print_scout_result(fed_result, "Fed tone", print_fed_tone_result)
        print_scout_result(
            onchain_result, "On-chain whales", print_onchain_whales_result
        )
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


def setup_project_files(template_root: Path, project_root: Path) -> dict[str, Any]:
    created_files: list[dict[str, str]] = []
    skipped_files: list[dict[str, str]] = []

    for source_rel, target_rel in SETUP_FILE_SPECS:
        source_path = template_root / source_rel
        target_path = project_root / target_rel

        if not source_path.exists():
            raise ConfigError(f"Template file not found: {source_path}")

        if target_path.exists():
            skipped_files.append(
                {"source": str(source_path), "target": str(target_path)}
            )
            continue

        target_path.parent.mkdir(parents=True, exist_ok=True)
        copyfile(source_path, target_path)
        created_files.append({"source": str(source_path), "target": str(target_path)})

    return {
        "agent": "setup",
        "status": "completed",
        "ok": True,
        "template_root": str(template_root),
        "project_root": str(project_root),
        "created_count": len(created_files),
        "skipped_count": len(skipped_files),
        "created_files": created_files,
        "skipped_files": skipped_files,
    }


def emit_setup(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return

    print(f"Project root: {payload['project_root']}")
    print(f"Templates: {payload['template_root']}")
    print(
        f"Created: {payload['created_count']} file(s), skipped: {payload['skipped_count']} existing file(s)"
    )
    for item in payload.get("created_files", []):
        print(f"- created {item['target']}")
    for item in payload.get("skipped_files", []):
        print(f"- kept existing {item['target']}")
    print("Re-running setup is safe: existing files are preserved.")


def print_scout_result(
    result: dict[str, Any],
    label: str,
    printer: Callable[..., None],
) -> None:
    if result.get("status") == "disabled":
        print(f"{label}: disabled in config.")
        return
    printer(result, as_json=False)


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
