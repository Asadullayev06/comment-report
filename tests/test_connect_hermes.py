import importlib.util
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
spec = importlib.util.spec_from_file_location("connect_hermes", Path(__file__).parents[1] / "scripts/connect_hermes_telegram.py")
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


def test_helper_preserves_existing_config_and_backup(tmp_path):
    config = tmp_path / "config.yaml"
    original = {"model": {"default": "existing-model"}, "platforms": {
        "telegram": {"enabled": True, "extra": {"other_setting": "unchanged"}},
        "discord": {"enabled": False}}}
    config.write_text(yaml.safe_dump(original), encoding="utf-8")
    backup = helper.configure(config, "http://report-service:18890")
    assert yaml.safe_load(backup.read_text()) == original
    updated = yaml.safe_load(config.read_text())
    assert updated["model"] == original["model"]
    assert updated["platforms"]["discord"] == original["platforms"]["discord"]
    extra = updated["platforms"]["telegram"]["extra"]
    assert extra["other_setting"] == "unchanged"
    assert extra["base_url"] == "http://report-service:18890/telegram/bot"
    assert extra["base_file_url"] == "http://report-service:18890/telegram/file/bot"
    assert extra["local_mode"] is False


def test_helper_rejects_invalid_url_without_editing(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("model: unchanged\n", encoding="utf-8")
    with pytest.raises(ValueError):
        helper.configure(config, "http://user:secret@example.com")
    assert config.read_text() == "model: unchanged\n"
