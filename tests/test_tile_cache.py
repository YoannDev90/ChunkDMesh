"""Tests for tile cache LRU eviction."""

from map_generator.tile_cache import TileCache


class TestTileCache:
    def test_lru_eviction(self, tmp_path):
        cache = TileCache(tmp_path, max_mem_size=3)
        cache.set_tile_png(0, 0, b"png0")
        cache.set_tile_png(1, 0, b"png1")
        cache.set_tile_png(2, 0, b"png2")
        cache.set_tile_png(3, 0, b"png3")
        assert len(cache._mem_cache) == 3
        key = "tile:0:0"
        assert key not in cache._mem_cache

    def test_access_refreshes_lru(self, tmp_path):
        cache = TileCache(tmp_path, max_mem_size=3)
        cache.set_tile_png(0, 0, b"a")
        cache.set_tile_png(1, 0, b"b")
        cache.set_tile_png(2, 0, b"c")
        _ = cache.get_tile_png(0, 0)
        cache.set_tile_png(3, 0, b"d")
        assert cache.get_tile_png(0, 0) == b"a"

    def test_disk_persistence(self, tmp_path):
        cache = TileCache(tmp_path, max_mem_size=1)
        cache.set_tile_png(5, 5, b"hello")
        cache2 = TileCache(tmp_path, max_mem_size=100)
        assert cache2.get_tile_png(5, 5) == b"hello"

    def test_hover_data(self, tmp_path):
        cache = TileCache(tmp_path, max_mem_size=10)
        data = {"block": "stone", "biome": "plains"}
        cache.set_hover_data(10, 20, data)
        assert cache.get_hover_data(10, 20) == data


def test_prune_removes_only_old_cache_files(tmp_path):
    import os
    import time

    cache = TileCache(tmp_path, max_mem_size=10)
    cache.set_tile_png(1, 2, b"old")
    cache.set_hover_data(1, 2, {"old": True})
    cache.set_tile_png(3, 4, b"new")

    old = time.time() - 10 * 86400
    for name in ("z5_x1_z2.png", "hover_1_2.json"):
        os.utime(tmp_path / name, (old, old))

    result = cache.prune(7 * 86400)

    assert result["removed"] == 2
    assert not (tmp_path / "z5_x1_z2.png").exists()
    assert not (tmp_path / "hover_1_2.json").exists()
    assert (tmp_path / "z5_x3_z4.png").exists()
    assert "tile:1:2" not in cache._mem_cache
    assert "hover:1:2" not in cache._mem_cache
