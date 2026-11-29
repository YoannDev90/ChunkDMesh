"""Tests for the map overview debounce and tile cache."""

import io
import time

import pytest
from PIL import Image


@pytest.fixture(autouse=True)
def reset_overview_state():
    from routes import map as map_routes

    map_routes._overview_cache = None
    map_routes._overview_dirty = False
    map_routes._overview_dirty_at = 0.0
    map_routes._overview_tile_cache.clear()
    map_routes._reset_overview_image()
    yield
    map_routes._overview_cache = None
    map_routes._overview_dirty = False
    map_routes._overview_dirty_at = 0.0
    map_routes._overview_tile_cache.clear()
    map_routes._reset_overview_image()


def _make_z5_tiles(cache_dir):
    cache_dir.mkdir(parents=True, exist_ok=True)
    for tx, tz, color in [(0, 0, (255, 0, 0)), (1, 0, (0, 255, 0))]:
        Image.new("RGB", (256, 256), color).save(cache_dir / f"z5_x{tx}_z{tz}.png")


def test_overview_is_reused_during_debounce(tmp_path, monkeypatch):
    from routes import map as map_routes

    _make_z5_tiles(tmp_path)
    first = map_routes._get_or_build_overview(tmp_path)
    assert first is not None
    assert (tmp_path / "_overview.png").exists()

    map_routes.invalidate_overview(tmp_path)
    assert (tmp_path / "_overview.png").exists()
    assert (tmp_path / "_overview.dirty").exists()

    calls = []

    def fake_build(cache_dir):
        calls.append(cache_dir)
        return (b"new", 512, 256, 0, 1, 0, 0)

    monkeypatch.setattr(map_routes, "_build_overview_image", fake_build)
    second = map_routes._get_or_build_overview(tmp_path)
    assert second is first
    assert calls == []

    monkeypatch.setattr(map_routes, "_overview_dirty_at", time.monotonic() - 100)
    third = map_routes._get_or_build_overview(tmp_path)
    assert third == (b"new", 512, 256, 0, 1, 0, 0)
    assert len(calls) == 1
    assert not (tmp_path / "_overview.dirty").exists()


def test_dirty_marker_blocks_persisted_overview(tmp_path):
    from routes import map as map_routes

    _make_z5_tiles(tmp_path)
    assert map_routes._get_or_build_overview(tmp_path) is not None
    assert map_routes._load_overview_cache(tmp_path) is not None

    map_routes.invalidate_overview(tmp_path)

    assert map_routes._load_overview_cache(tmp_path) is None


def test_overview_downscales_into_target_canvas(tmp_path):
    from routes import map as map_routes

    cache_dir = tmp_path
    cache_dir.mkdir(parents=True, exist_ok=True)
    for tx in range(4):
        for tz in range(4):
            Image.new("RGB", (256, 256), (tx * 40, tz * 40, 0)).save(cache_dir / f"z5_x{tx}_z{tz}.png")

    result = map_routes._build_overview_image(cache_dir)

    assert result is not None
    data, full_w, full_h, min_cx, max_cx, min_cz, max_cz = result
    assert (full_w, full_h) == (1024, 1024)
    assert (min_cx, max_cx, min_cz, max_cz) == (0, 3, 0, 3)
    image = Image.open(io.BytesIO(data))
    assert image.size == (512, 512)
    assert image.getpixel((0, 0)) == (0, 0, 0)
    assert image.getpixel((511, 511)) != (34, 34, 34)


def test_extract_tile_is_cached(tmp_path, monkeypatch):
    from routes import map as map_routes

    image = Image.new("RGB", (512, 512), (1, 2, 3))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    overview = (buf.getvalue(), 512, 512, 0, 1, 0, 1)
    monkeypatch.setattr(map_routes, "_get_or_build_overview", lambda cache_dir: overview)

    first = map_routes._extract_tile_from_overview(0, 0, 0, tmp_path)
    second = map_routes._extract_tile_from_overview(0, 0, 0, tmp_path)

    assert first == second
    assert (0, 0, 0) in map_routes._overview_tile_cache


def test_low_zoom_tile_is_persisted_and_reused(tmp_path, monkeypatch):
    from routes import map as map_routes

    _make_z5_tiles(tmp_path)
    first = map_routes._extract_tile_from_overview(0, 0, 0, tmp_path)
    assert first is not None

    tile_path = tmp_path / "_overview_tiles" / "z0_x0_z0.png"
    assert tile_path.exists()
    assert tile_path.read_bytes() == first

    map_routes._overview_tile_cache.clear()
    monkeypatch.setattr(
        map_routes,
        "_get_or_build_overview",
        lambda cache_dir: (_ for _ in ()).throw(AssertionError("overview should not be rebuilt")),
    )
    assert map_routes._extract_tile_from_overview(0, 0, 0, tmp_path) == first


def test_overview_rebuild_clears_derived_tiles(tmp_path, monkeypatch):
    from routes import map as map_routes

    _make_z5_tiles(tmp_path)
    assert map_routes._extract_tile_from_overview(0, 0, 0, tmp_path) is not None
    tile_path = tmp_path / "_overview_tiles" / "z0_x0_z0.png"
    assert tile_path.exists()

    map_routes.invalidate_overview(tmp_path)
    monkeypatch.setattr(map_routes, "_overview_dirty_at", time.monotonic() - 100)
    assert map_routes._get_or_build_overview(tmp_path) is not None

    assert not tile_path.exists()
