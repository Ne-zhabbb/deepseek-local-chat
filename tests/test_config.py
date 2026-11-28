import json

import pytest

from app import config


def test_defaults_have_controls():
    defaults = config.defaults()
    for key in ("models", "model_capabilities", "defaults", "pricing", "theme", "send_on_enter"):
        assert key in defaults
    assert defaults["pricing"]["prices"]["deepseek-flash"] == {"hit": 0.003, "miss": 0.15, "out": 0.6}
    assert defaults["model_capabilities"]["deepseek-v4-pro"]["tools"] is False


def test_save_and_reload(tmp_path, monkeypatch, clean_config):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "CONFIG_PATH", path)

    saved = config.save_config({
        "theme": "light",
        "model_default": "deepseek-v4-pro",
        "defaults": {"temperature": 0.5, "max_tokens": 2048},
        "pricing": {"prices": {"deepseek-flash": {"hit": 0.001, "miss": 0.2, "out": 0.7}}},
    })
    assert saved["theme"] == "light"
    assert config.CONFIG["theme"] == "light"
    assert config.CONFIG["defaults"]["temperature"] == 0.5
    assert config.CONFIG["pricing"]["prices"]["deepseek-flash"]["out"] == 0.7

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["model_default"] == "deepseek-v4-pro"
    assert config.load_config()["theme"] == "light"


@pytest.mark.parametrize("patch", [
    {"port": 0},
    {"port": 70000},
    {"models": []},
    {"models": ["плохое имя"]},
    {"model_default": "not-in-list"},
    {"theme": "blue"},
    {"defaults": {"temperature": 3}},
    {"defaults": {"reasoning_effort": "ultra"}},
    {"pricing": {"peak_windows": [[5, 5]]}},
    {"pricing": {"prices": {"deepseek-flash": {"hit": -1}}}},
    {"max_output_tokens": 500_000},
])
def test_invalid_settings_rejected(tmp_path, monkeypatch, clean_config, patch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    with pytest.raises(ValueError):
        config.save_config(patch)
    assert not path.exists()


def test_reset_restores_factory(tmp_path, monkeypatch, clean_config):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.json")
    config.save_config({"theme": "light"})
    reset = config.reset_config()
    assert reset["theme"] == "dark"
    assert config.CONFIG["theme"] == "dark"
