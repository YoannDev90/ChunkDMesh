"""Tests for world-config value coercion."""

import json5
from config import Config


def _write_config(tmp_path, **overrides):
    data = {
        "minecraft_version": "1.20.4",
        "minecraft_loader": "fabric",
        "loader_version": "0.15.0",
        "chunky_version": "1.4.0",
        "world_name": "TestWorld",
        "dimension": "overworld",
        "center": [10, 20],
        "seed": 42,
        "radius": 512,
        "shape": "square",
        "pattern": "regions",
        "max_clients": 50,
        "chunk_format": "sha256",
        "verification": False,
    }
    data.update(overrides)
    path = tmp_path / "world_config.json5"
    with open(path, "w") as f:
        json5.dump(data, f)
    return path


def test_string_values_are_coerced(tmp_path):
    path = _write_config(
        tmp_path,
        radius="512",
        max_clients="50",
        seed="42",
        verification="false",
        center=["10", "20"],
    )
    config = Config(str(path))

    assert config.radius == 512
    assert config.max_clients == 50
    assert config.seed == 42.0
    assert config.verification is False
    assert config.center == [10.0, 20.0]


def test_invalid_values_fall_back(tmp_path):
    path = _write_config(
        tmp_path,
        radius="nope",
        max_clients="nope",
        seed="nope",
        verification="maybe",
    )
    config = Config(str(path))

    assert config.radius == 1024
    assert config.max_clients == 100
    assert isinstance(config.seed, int)
    assert config.verification is False


def test_boolean_strings_are_accepted(tmp_path):
    config = Config(str(_write_config(tmp_path, verification="yes")))
    assert config.verification is True


def test_max_clients_is_clamped(tmp_path):
    config = Config(str(_write_config(tmp_path, max_clients="500")))
    assert config.max_clients == 100


def test_unknown_chunk_format_falls_back_to_sha256(tmp_path):
    assert Config(str(_write_config(tmp_path, chunk_format="brotli"))).chunk_format == "sha256"


def test_chunk_format_is_lowercased(tmp_path):
    assert Config(str(_write_config(tmp_path, chunk_format="ZLIB"))).chunk_format == "zlib"


def test_map_style_defaults_to_satellite(tmp_path):
    config = Config(str(_write_config(tmp_path)))

    assert config.map_style == "satellite"
    assert config.map_satellite == {}


def test_map_style_and_tuning_are_loaded(tmp_path):
    config = Config(
        str(
            _write_config(
                tmp_path,
                map_style="XAERO",
                map_satellite={"hillshade_strength": 0.9},
            )
        )
    )

    assert config.map_style == "xaero"
    assert config.map_satellite == {"hillshade_strength": 0.9}


def test_zero_seed_is_preserved(tmp_path):
    config = Config(str(_write_config(tmp_path, seed=0)))
    assert config.seed == 0.0


def test_whitespace_versions_are_unconfigured(tmp_path):
    path = _write_config(
        tmp_path,
        minecraft_version="   ",
        minecraft_loader="",
        loader_version=None,
        chunky_version=" ",
    )
    assert Config(str(path)).is_unconfigured()


def test_partial_versions_are_unconfigured(tmp_path):
    path = _write_config(
        tmp_path,
        minecraft_version="1.20.4",
        minecraft_loader="",
        loader_version="",
        chunky_version="",
    )
    assert Config(str(path)).is_unconfigured()
