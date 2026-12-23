"""Deployment platforms may create empty optional environment variables."""

from src.config import Settings


def test_empty_numeric_environment_uses_defaults(monkeypatch):
    for key in ("LLM_BATCH_SIZE", "LLM_BATCH_FLUSH_SECONDS", "LLM_ALERT_SEVERITY_THRESHOLD"):
        monkeypatch.setenv(key, "")
    config = Settings(_env_file=None)
    assert config.LLM_BATCH_SIZE == 40
    assert config.LLM_BATCH_FLUSH_SECONDS == 4.0
    assert config.LLM_ALERT_SEVERITY_THRESHOLD == 7


def test_configured_values_and_false_are_preserved(monkeypatch):
    monkeypatch.setenv("LLM_BATCH_SIZE", "20")
    monkeypatch.setenv("LLM_BATCH_FLUSH_SECONDS", "6.5")
    monkeypatch.setenv("LLM_ALERT_SEVERITY_THRESHOLD", "8")
    monkeypatch.setenv("TELEGRAM_SHARED_BOT", "false")
    config = Settings(_env_file=None)
    assert config.LLM_BATCH_SIZE == 20
    assert config.LLM_BATCH_FLUSH_SECONDS == 6.5
    assert config.LLM_ALERT_SEVERITY_THRESHOLD == 8
    assert config.TELEGRAM_SHARED_BOT is False
