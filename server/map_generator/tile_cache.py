import json
import logging
import threading
import time
from collections import OrderedDict
from pathlib import Path

from constants import TILE_CACHE_MAX_SIZE

logger = logging.getLogger(__name__)


class TileCache:
    """Disk + memory cache for tile PNGs and hover data."""

    def __init__(self, disk_path: Path, max_mem_size: int = TILE_CACHE_MAX_SIZE):
        """Initialize cache with disk path and in-memory LRU limit."""
        self.disk_path = disk_path
        self.disk_path.mkdir(parents=True, exist_ok=True)
        self._mem_cache: OrderedDict[str, bytes | dict] = OrderedDict()
        self._max_mem_size = max_mem_size
        self._lock = threading.Lock()

    def _evict(self):
        """Evict oldest entries from memory cache when over limit."""
        while len(self._mem_cache) > self._max_mem_size:
            self._mem_cache.popitem(last=False)

    def _tile_path(self, chunk_x: int, chunk_z: int) -> Path:
        return self.disk_path / f"z5_x{chunk_x}_z{chunk_z}.png"

    def get_tile_png(self, chunk_x: int, chunk_z: int) -> bytes | None:
        """Retrieve tile PNG from memory or disk cache."""
        key = f"tile:{chunk_x}:{chunk_z}"
        with self._lock:
            if key in self._mem_cache:
                cached = self._mem_cache[key]
                self._mem_cache.move_to_end(key)
                if isinstance(cached, bytes):
                    return cached

            path = self._tile_path(chunk_x, chunk_z)
            if path.exists():
                data = path.read_bytes()
                self._mem_cache[key] = data
                self._evict()
                return data
            return None

    def set_tile_png(self, chunk_x: int, chunk_z: int, png_data: bytes):
        """Store tile PNG to disk and memory cache."""
        key = f"tile:{chunk_x}:{chunk_z}"
        path = self._tile_path(chunk_x, chunk_z)
        with self._lock:
            path.write_bytes(png_data)
            self._mem_cache[key] = png_data
            self._evict()

    def _hover_path(self, chunk_x: int, chunk_z: int) -> Path:
        return self.disk_path / f"hover_{chunk_x}_{chunk_z}.json"

    def get_hover_data(self, chunk_x: int, chunk_z: int) -> dict | None:
        """Retrieve hover/terrain data from memory or disk cache."""
        key = f"hover:{chunk_x}:{chunk_z}"
        with self._lock:
            if key in self._mem_cache:
                cached = self._mem_cache[key]
                self._mem_cache.move_to_end(key)
                if isinstance(cached, dict):
                    return cached

            path = self._hover_path(chunk_x, chunk_z)
            if path.exists():
                try:
                    data = json.loads(path.read_text())
                    self._mem_cache[key] = data
                    self._evict()
                    return data
                except Exception as e:
                    logger.warning("Failed to read hover cache %s: %s", path, e)
            return None

    def set_hover_data(self, chunk_x: int, chunk_z: int, data: dict):
        """Store hover/terrain data to disk and memory cache."""
        key = f"hover:{chunk_x}:{chunk_z}"
        path = self._hover_path(chunk_x, chunk_z)
        try:
            with self._lock:
                path.write_text(json.dumps(data))
                self._mem_cache[key] = data
                self._evict()
        except Exception as e:
            logger.warning("Failed to write hover cache %s: %s", path, e)

    def prune(self, max_age_seconds: int) -> dict:
        """Delete tile/hover files older than max_age_seconds."""
        cutoff = time.time() - max_age_seconds
        removed = 0
        freed = 0
        with self._lock:
            for path in self.disk_path.iterdir():
                if not path.is_file():
                    continue
                try:
                    if path.stat().st_mtime >= cutoff:
                        continue
                except OSError:
                    continue

                key = None
                if path.name.startswith("z5_x") and path.suffix == ".png":
                    try:
                        _, coords = path.stem.split("x", 1)
                        x, z = coords.split("_z")
                        key = f"tile:{x}:{z}"
                    except ValueError:
                        pass
                elif path.name.startswith("hover_") and path.suffix == ".json":
                    try:
                        coords = path.stem.removeprefix("hover_")
                        x, z = coords.split("_")
                        key = f"hover:{x}:{z}"
                    except ValueError:
                        pass
                if key is None:
                    continue

                try:
                    freed += path.stat().st_size
                    path.unlink()
                except OSError:
                    continue
                self._mem_cache.pop(key, None)
                removed += 1

        logger.info("Pruned %d cache files, freed %.1f MB", removed, freed / (1024 * 1024))
        return {"removed": removed, "freed_mb": round(freed / (1024 * 1024), 1)}

    def invalidate_tile(self, chunk_x: int, chunk_z: int):
        """Remove tile and hover data from cache."""
        key = f"tile:{chunk_x}:{chunk_z}"
        path = self._tile_path(chunk_x, chunk_z)
        hover_key = f"hover:{chunk_x}:{chunk_z}"
        hover_path = self._hover_path(chunk_x, chunk_z)
        with self._lock:
            self._mem_cache.pop(key, None)
            self._mem_cache.pop(hover_key, None)
            path.unlink(missing_ok=True)
            hover_path.unlink(missing_ok=True)
