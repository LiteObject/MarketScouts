import json
import os
import subprocess
import sys
from pathlib import Path

from marketscouts.cli import AGENT_CHOICES
from marketscouts.db import init_db

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_status_does_not_print_secret_values(tmp_path):
    config_path = tmp_path / "agents.yaml"
    database_path = tmp_path / "state.db"
    config_path.write_text(
        f"""
database_path: {database_path.as_posix()}
log_dir: {(tmp_path / "logs").as_posix()}
model: {{}}
sec: {{}}
consensus: {{}}
scouts: {{}}
dispatch:
  telegram_enabled: true
  dry_run: true
""",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["TELEGRAM_BOT_TOKEN"] = "super-secret-token"
    env["TELEGRAM_CHAT_ID"] = "super-secret-chat"

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "marketscouts",
            "status",
            "--config",
            str(config_path),
        ],
        cwd=os.getcwd(),
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )

    assert result.returncode == 0
    assert "super-secret-token" not in result.stdout
    assert "super-secret-chat" not in result.stdout
    assert "Telegram bot token configured: True" in result.stdout


def test_cli_exposes_phase4_scout_choices():
    for agent_name in [
        "insider-buys",
        "institutional-holdings",
        "fed-tone",
        "onchain-whales",
    ]:
        assert agent_name in AGENT_CHOICES


def test_setup_creates_missing_files_without_overwriting(tmp_path):
    project_root = tmp_path / "project"
    (project_root / "config").mkdir(parents=True)
    (project_root / ".env").write_text("KEEP_THIS=.env\n", encoding="utf-8")
    (project_root / "config" / "portfolio_current.json").write_text(
        '{"keep": true}\n', encoding="utf-8"
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "marketscouts",
            "setup",
            "--project-root",
            str(project_root),
            "--template-root",
            str(REPO_ROOT),
            "--json",
        ],
        cwd=REPO_ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["created_count"] == 2
    assert payload["skipped_count"] == 2
    assert (project_root / "config" / "agents.yaml").exists()
    assert (project_root / "config" / "portfolio_target.json").exists()
    assert (project_root / ".env").read_text(encoding="utf-8") == "KEEP_THIS=.env\n"
    assert (project_root / "config" / "portfolio_current.json").read_text(
        encoding="utf-8"
    ) == '{"keep": true}\n'


def test_smoke_test_runs_local_loop(tmp_path):
    database_path = tmp_path / "state.db"
    log_dir = tmp_path / "logs"
    config_path = tmp_path / "agents.yaml"
    env_path = tmp_path / ".env"
    config_path.write_text(
        f"""
database_path: {database_path.as_posix()}
log_dir: {log_dir.as_posix()}
model:
  default: claude-sonnet-4-5-20250929
  fast: claude-haiku-4-5-20250630
sec:
  user_agent: MarketScouts contact@example.com
consensus:
  min_agree: 3
  window_days: 7
  cooldown_hours: 72
scouts:
  portfolio_drift:
    enabled: true
    drift_threshold_pp: 5.0
dispatch:
  telegram_enabled: true
  dry_run: false
""",
        encoding="utf-8",
    )
    env_path.write_text("", encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "marketscouts",
            "smoke-test",
            "--config",
            str(config_path),
            "--env-file",
            str(env_path),
            "--json",
        ],
        cwd=REPO_ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["seed_demo_signals"]["status"] == "seeded"
    assert payload["portfolio_drift"]["status"] == "signal_written"
    assert payload["consensus"]["status"] == "consensus_created"
    assert payload["telegram_dispatch"]["status"] == "dry_run"


def test_run_all_scouts_skips_disabled_scouts(tmp_path):
    database_path = tmp_path / "state.db"
    log_dir = tmp_path / "logs"
    config_path = tmp_path / "agents.yaml"
    env_path = tmp_path / ".env"
    init_db(database_path)
    config_path.write_text(
        f"""
database_path: {database_path.as_posix()}
log_dir: {log_dir.as_posix()}
model: {{}}
sec: {{}}
consensus: {{}}
scouts:
  insider_buys:
    enabled: false
  institutional_holdings:
    enabled: false
  fed_tone:
    enabled: false
  onchain_whales:
    enabled: false
  portfolio_drift:
    enabled: false
dispatch:
  telegram_enabled: false
  dry_run: false
""",
        encoding="utf-8",
    )
    env_path.write_text("", encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "marketscouts",
            "run-all-scouts",
            "--config",
            str(config_path),
            "--env-file",
            str(env_path),
            "--json",
        ],
        cwd=REPO_ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    for scout_result in [
        payload["portfolio_drift"],
        payload["insider_buys"],
        payload["institutional_holdings"],
        payload["fed_tone"],
        payload["onchain_whales"],
    ]:
        assert scout_result["status"] == "disabled"
    assert payload["consensus"]["status"] == "no_consensus"
    assert payload["telegram_dispatch"]["status"] == "idle"
