import os
import subprocess
import sys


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
