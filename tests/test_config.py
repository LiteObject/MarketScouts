from marketscouts.config import load_config


def test_load_config_expands_paths(tmp_path):
    config_path = tmp_path / "agents.yaml"
    database_path = tmp_path / "state.db"
    log_dir = tmp_path / "logs"
    config_path.write_text(
        f"""
database_path: {database_path.as_posix()}
log_dir: {log_dir.as_posix()}
model:
  provider: ollama
  default: llama3.1:8b-instruct
  fast: llama3.2:3b-instruct
  ollama:
    base_url: http://localhost:11434
sec: {{}}
consensus: {{}}
scouts:
  portfolio_drift:
    enabled: true
dispatch:
  telegram_enabled: true
  dry_run: true
""",
        encoding="utf-8",
    )

    config = load_config(config_path=config_path, env_path=tmp_path / ".env")

    assert config.database_path == database_path.resolve()
    assert config.log_dir == log_dir.resolve()
    assert config.enabled_scouts == ["portfolio-drift"]
    assert config.model["provider"] == "ollama"
    assert config.telegram_enabled is True
    assert config.dry_run is True
