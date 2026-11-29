"""Tests for server-side tile and hover rendering fallback."""

import asyncio

import pytest
from fastapi import HTTPException


@pytest.fixture(autouse=True)
def restore_map_generator():
    from routes import map as map_routes

    previous = map_routes._map_generator
    yield
    map_routes._map_generator = previous


class FakeConfig:
    def __init__(self, root):
        self.region_dir = str(root / "regions")
        self.tile_cache_dir = str(root / "cache")


class FakeCache:
    def __init__(self):
        self.tiles = {}
        self.hover = {}

    def get_tile_png(self, x, z):
        return self.tiles.get((x, z))

    def set_tile_png(self, x, z, data):
        self.tiles[(x, z)] = data

    def get_hover_data(self, x, z):
        return self.hover.get((x, z))

    def set_hover_data(self, x, z, data):
        self.hover[(x, z)] = data


class FakeTiler:
    def __init__(self):
        self.calls = []

    def render_chunk(self, region_path, x, z):
        self.calls.append((region_path, x, z))
        return b"png", {"heights": [[64]], "has_caves": [[False]], "water_map": [[False]]}


class FakeHover:
    def _compute_metadata(self, terrain):
        return {"min_height": 64, "max_height": 64}

    def get_hover_data(self, x, z):
        return {"chunk": {"x": x, "z": z}, "terrain": {"heights": [[64]]}}

    def get_block_at_pixel(self, x, z, local_x, local_z):
        return {
            "block": {"id": 1, "name": "minecraft:stone", "height": 64},
            "biome": {"id": -1, "name": "minecraft:plains"},
            "coords": {
                "chunk_x": x,
                "chunk_z": z,
                "local_x": local_x,
                "local_z": local_z,
                "world_x": x * 16 + local_x,
                "world_z": z * 16 + local_z,
                "y": 64,
            },
        }


def _install(monkeypatch, tmp_path):
    from routes import map as map_routes

    cache = FakeCache()
    tiler = FakeTiler()
    regions = tmp_path / "regions"
    regions.mkdir()
    (regions / "r.1.2.mca").write_bytes(b"region")
    (regions / "r.0.0.mca").write_bytes(b"region")
    monkeypatch.setattr(
        map_routes,
        "_map_generator",
        {
            "config": FakeConfig(tmp_path),
            "cache": cache,
            "tiler": tiler,
            "hover": FakeHover(),
        },
    )
    return cache, tiler


def test_tile_fallback_renders_and_caches(monkeypatch, tmp_path):
    from routes import map as map_routes

    cache, tiler = _install(monkeypatch, tmp_path)
    response = asyncio.run(map_routes.map_tile(5, 33, 65))

    assert response.status_code == 200
    assert response.body == b"png"
    assert cache.tiles[(33, 65)] == b"png"
    assert (33, 65) in cache.hover
    assert tiler.calls[0][0].endswith("r.1.2.mca")


def test_hover_fallback_uses_service(monkeypatch, tmp_path):
    from routes import map as map_routes

    _install(monkeypatch, tmp_path)
    response = asyncio.run(map_routes.map_hover_data(4, 5))

    assert response.status_code == 200
    assert b'"chunk"' in response.body


def test_hover_pixel_returns_block_data(monkeypatch, tmp_path):
    from routes import map as map_routes

    _install(monkeypatch, tmp_path)
    response = asyncio.run(map_routes.map_hover_pixel(4, 5, 3, 7))

    assert response.status_code == 200
    assert b'"minecraft:stone"' in response.body
    assert b'"world_x":67' in response.body


def test_missing_tile_still_404(monkeypatch, tmp_path):
    from routes import map as map_routes

    cache, _ = _install(monkeypatch, tmp_path)
    cache.get_tile_png = lambda x, z: None
    map_routes._map_generator.pop("tiler")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(map_routes.map_tile(5, 0, 0))
    assert exc.value.status_code == 404
