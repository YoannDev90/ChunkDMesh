"""Tests for world config path resolution."""

from pathlib import Path

from config import Config, _default_config_path


def test_env_override(monkeypatch):
    monkeypatch.setenv("CHUNKMESH_CONFIG_PATH", "/tmp/custom-world.json5")
    assert _default_config_path() == "/tmp/custom-world.json5"


def test_source_template_is_found(monkeypatch):
    monkeypatch.delenv("CHUNKMESH_CONFIG_PATH", raising=False)
    path = Path(_default_config_path())
    assert path.name == "world_config.json5"
    assert path.exists()


def test_config_loads_from_source_template(monkeypatch):
    monkeypatch.delenv("CHUNKMESH_CONFIG_PATH", raising=False)
    config = Config()
    assert config.is_unconfigured()
