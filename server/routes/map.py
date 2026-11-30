"""Map generator routes: tile rendering, hover data."""

from __future__ import annotations

import io
import json
import logging
import shutil
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from anyio import to_thread
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates

logger = logging.getLogger(__name__)

_SRV = Path(__file__).resolve().parent.parent
_DATA = _SRV.parent / "data"

router = APIRouter(tags=["map"])
templates = Jinja2Templates(directory=str(_SRV / "templates"))

_map_generator = None
_map_generator_lock = threading.Lock()

# Overview cache: image + metadata (bounds + resolution at full scale)
_overview_cache: tuple[bytes, int, int, int, int, int, int] | None = None
# (png_data, full_w, full_h, min_chunk_x, max_chunk_x, min_chunk_z, max_chunk_z)
_overview_image_cache: tuple[bytes, Any] | None = None
_overview_tile_cache: OrderedDict[tuple[int, int, int], bytes] = OrderedDict()
_overview_dirty = False
_overview_dirty_at = 0.0
_OVERVIEW_DEBOUNCE_SECONDS = 30.0
_OVERVIEW_TILE_CACHE_MAX = 2048
_OVERVIEW_TILES_DIR = "_overview_tiles"

_overview_lock = threading.Lock()
_OVERVIEW_DIRTY_FILE = "_overview.dirty"

_regions_cache: dict[tuple[object, ...], tuple[float, dict]] = {}
_REGIONS_CACHE_TTL = 5.0
_REGIONS_CACHE_MAX = 64


def _init_map_generator():
    """Lazy-init map generator with TileCache and MapConfig."""
    global _map_generator
    if _map_generator is not None:
        return _map_generator

    with _map_generator_lock:
        if _map_generator is not None:
            return _map_generator

        from map_generator import HoverService, MapConfig, RustTiler, TileCache

        map_cfg = MapConfig.from_flat_regions_dir(str(_DATA / "regions"))
        try:
            from config import Config

            config = Config()
            if config.dimension in ("overworld", "nether", "end"):
                map_cfg.dimension = config.dimension
            if config.map_style in ("xaero", "satellite"):
                map_cfg.render_style = config.map_style
            if isinstance(config.map_satellite, dict):
                map_cfg.satellite = config.map_satellite
        except Exception:
            pass

        cache_dir = _DATA / ".map_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache = TileCache(cache_dir)

        render_config = {
            "enable_shading": map_cfg.enable_shading,
            "enable_biome_tint": map_cfg.enable_biome_tint,
            "enable_waterflow": map_cfg.enable_waterflow,
            "style": map_cfg.render_style,
            "satellite": map_cfg.satellite,
            "shading": {
                "terrain_depth": map_cfg.terrain_depth,
                "terrain_slopes": map_cfg.terrain_slopes,
                "biome_blending": map_cfg.biome_blending,
                "dimension": map_cfg.dimension,
            },
        }
        render_config_path = cache_dir / "render_config.json"
        render_config_path.write_text(json.dumps(render_config))

        tiler = RustTiler(
            map_cfg.rust_binary,
            palette_path=map_cfg.palette_path,
            biome_colors_path=map_cfg.biome_colors_path,
            biome_tints_path=map_cfg.biome_tints_path,
            config_path=str(render_config_path),
        )

        _map_generator = {
            "config": map_cfg,
            "cache": cache,
            "tiler": tiler,
            "hover": HoverService(map_cfg.region_dir, tiler, cache),
        }
        return _map_generator


def _region_path(mg: dict, chunk_x: int, chunk_z: int) -> Path:
    """Return the flat region file containing a chunk."""
    return Path(mg["config"].region_dir) / f"r.{chunk_x >> 5}.{chunk_z >> 5}.mca"


def _build_overview_image(cache_dir: Path) -> tuple[bytes, int, int, int, int, int, int] | None:
    """Build overview from all zoom-5 tiles.

    Returns (png_data, full_w, full_h, min_cx, max_cx, min_cz, max_cz)
    where full_w/h is pixel size before downscale (used for coordinate mapping).
    """
    try:
        from PIL import Image
    except ImportError:
        return None

    tile_files = list(cache_dir.glob("z5_x*_z*.png"))
    if not tile_files:
        return None

    tiles = []
    for f in tile_files:
        name = f.stem
        parts = name.split("_")
        try:
            tx = int(parts[1].removeprefix("x"))
            tz = int(parts[2].removeprefix("z"))
            tiles.append((tx, tz, f))
        except (IndexError, ValueError):
            continue

    if not tiles:
        return None

    sample = Image.open(tiles[0][2])
    tile_w, tile_h = sample.size
    sample.close()

    min_cx = min(t[0] for t in tiles)
    max_cx = max(t[0] for t in tiles)
    min_cz = min(t[1] for t in tiles)
    max_cz = max(t[1] for t in tiles)

    cols = max_cx - min_cx + 1
    rows = max_cz - min_cz + 1

    full_w = cols * tile_w
    full_h = rows * tile_h

    # Scale directly into the target canvas instead of assembling a full-size
    # image first; large worlds would otherwise allocate gigabytes before the
    # final resize.
    max_dim = 512
    scale = min(1.0, max_dim / full_w, max_dim / full_h)
    out_w = max(1, int(full_w * scale))
    out_h = max(1, int(full_h * scale))
    assembled = Image.new("RGB", (out_w, out_h), (34, 34, 34))

    for tx, tz, path in tiles:
        try:
            px = (tx - min_cx) * tile_w
            pz = (tz - min_cz) * tile_h
            x0 = min(out_w, round(px * scale))
            z0 = min(out_h, round(pz * scale))
            x1 = min(out_w, round((px + tile_w) * scale))
            z1 = min(out_h, round((pz + tile_h) * scale))
            if x1 <= x0 or z1 <= z0:
                continue

            tile_img: Image.Image = Image.open(path)
            try:
                target = (x1 - x0, z1 - z0)
                if tile_img.size != target:
                    resized = tile_img.resize(target, Image.Resampling.LANCZOS)
                    tile_img.close()
                    tile_img = resized
                assembled.paste(tile_img, (x0, z0))
            finally:
                tile_img.close()
        except Exception as e:
            logger.warning("Failed to read tile %s: %s", path, e)

    buf = io.BytesIO()
    assembled.save(buf, format="PNG", compress_level=6)
    assembled.close()
    return (buf.getvalue(), full_w, full_h, min_cx, max_cx, min_cz, max_cz)


def _reset_overview_image() -> None:
    """Drop the decoded overview image reference."""
    global _overview_image_cache
    _overview_image_cache = None


def _get_overview_image(ov_data: bytes):
    """Return a decoded overview image, reusing it across tile requests."""
    global _overview_image_cache
    if _overview_image_cache is not None and _overview_image_cache[0] is ov_data:
        return _overview_image_cache[1]

    from PIL import Image

    _reset_overview_image()
    image = Image.open(io.BytesIO(ov_data))
    _overview_image_cache = (ov_data, image)
    return image


def _cache_overview_tile(key: tuple[int, int, int], data: bytes) -> None:
    """Store a rendered z0-z4 tile in the bounded LRU cache."""
    _overview_tile_cache[key] = data
    _overview_tile_cache.move_to_end(key)
    while len(_overview_tile_cache) > _OVERVIEW_TILE_CACHE_MAX:
        _overview_tile_cache.popitem(last=False)


def _overview_tiles_dir(cache_dir: Path) -> Path:
    return cache_dir / _OVERVIEW_TILES_DIR


def _overview_tile_path(cache_dir: Path, key: tuple[int, int, int]) -> Path:
    zoom, tx, tz = key
    return _overview_tiles_dir(cache_dir) / f"z{zoom}_x{tx}_z{tz}.png"


def _read_overview_tile(cache_dir: Path, key: tuple[int, int, int]) -> bytes | None:
    path = _overview_tile_path(cache_dir, key)
    if not path.exists():
        return None
    try:
        return path.read_bytes()
    except OSError as exc:
        logger.warning("Failed to read overview tile %s: %s", path, exc)
        return None


def _write_overview_tile(cache_dir: Path, key: tuple[int, int, int], data: bytes) -> None:
    path = _overview_tile_path(cache_dir, key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
    except OSError as exc:
        logger.warning("Failed to write overview tile %s: %s", path, exc)


def _clear_overview_tiles(cache_dir: Path) -> None:
    shutil.rmtree(_overview_tiles_dir(cache_dir), ignore_errors=True)


def _load_overview_cache(cache_dir: Path) -> tuple[bytes, int, int, int, int, int, int] | None:
    """Load a persisted overview image and its metadata."""
    if (cache_dir / _OVERVIEW_DIRTY_FILE).exists():
        return None
    overview_path = cache_dir / "_overview.png"
    meta_path = cache_dir / "_overview_meta.txt"
    if not overview_path.exists() or not meta_path.exists():
        return None
    try:
        parts = meta_path.read_text().strip().split(",")
        fw, fh, mnx, mxx, mnz, mxz = map(int, parts)
        return (overview_path.read_bytes(), fw, fh, mnx, mxx, mnz, mxz)
    except Exception:
        return None


def _write_overview_cache(result: tuple[bytes, int, int, int, int, int, int], cache_dir: Path) -> None:
    """Atomically persist the overview image and metadata."""
    data, fw, fh, mnx, mxx, mnz, mxz = result
    overview_path = cache_dir / "_overview.png"
    meta_path = cache_dir / "_overview_meta.txt"

    overview_tmp = overview_path.with_name(overview_path.name + ".tmp")
    overview_tmp.write_bytes(data)
    overview_tmp.replace(overview_path)

    meta_tmp = meta_path.with_name(meta_path.name + ".tmp")
    meta_tmp.write_text(f"{fw},{fh},{mnx},{mxx},{mnz},{mxz}")
    meta_tmp.replace(meta_path)
    (cache_dir / _OVERVIEW_DIRTY_FILE).unlink(missing_ok=True)


def _get_or_build_overview(cache_dir: Path, force: bool = False) -> tuple[bytes, int, int, int, int, int, int] | None:
    """Return the overview, rebuilding it at most once per debounce window.

    The previous overview stays available while new tiles arrive, so map
    requests never block on a full rebuild unless the debounce window elapsed.
    """
    global _overview_cache, _overview_dirty

    now = time.monotonic()
    if (
        not force
        and _overview_cache is not None
        and (not _overview_dirty or now - _overview_dirty_at < _OVERVIEW_DEBOUNCE_SECONDS)
    ):
        return _overview_cache

    with _overview_lock:
        now = time.monotonic()
        if (
            not force
            and _overview_cache is not None
            and (not _overview_dirty or now - _overview_dirty_at < _OVERVIEW_DEBOUNCE_SECONDS)
        ):
            return _overview_cache

        if _overview_cache is None:
            loaded = _load_overview_cache(cache_dir)
            if loaded is not None:
                _overview_cache = loaded
                if not force and (not _overview_dirty or now - _overview_dirty_at < _OVERVIEW_DEBOUNCE_SECONDS):
                    return _overview_cache

        result = _build_overview_image(cache_dir)
        if result is None:
            return _overview_cache

        _overview_cache = result
        _overview_dirty = False
        _reset_overview_image()
        _overview_tile_cache.clear()
        _clear_overview_tiles(cache_dir)
        try:
            _write_overview_cache(result, cache_dir)
        except Exception as e:
            logger.warning("Failed to write overview cache: %s", e)
        return result


def _extract_tile_from_overview(
    zoom: int,
    tx: int,
    tz: int,
    cache_dir: Path,
) -> bytes | None:
    """Extract a 256x256 tile for zoom < 5 from the overview image."""
    cache_key = (zoom, tx, tz)
    cached = _overview_tile_cache.get(cache_key)
    if cached is not None:
        _overview_tile_cache.move_to_end(cache_key)
        return cached

    persisted = _read_overview_tile(cache_dir, cache_key)
    if persisted is not None:
        _cache_overview_tile(cache_key, persisted)
        return persisted

    ov = _get_or_build_overview(cache_dir)
    if ov is None:
        return None

    from PIL import Image

    ov_data, full_w, full_h, min_cx, max_cx, min_cz, max_cz = ov
    ov_img = _get_overview_image(ov_data)
    ov_w, ov_h = ov_img.size

    # Scale from overview pixels to full-resolution pixels
    scale_to_full_x = full_w / ov_w
    scale_to_full_y = full_h / ov_h

    # At zoom z, 1 tile = 2^(9-z) blocks = 2^(5-z) chunks
    chunks_per_tile = 1 << (5 - zoom)
    blocks_per_tile = chunks_per_tile * 16

    # Tile (tx, tz) covers blocks [tx * blocks_per_tile, (tx+1) * blocks_per_tile) in X, same for Z
    block_start_x = tx * blocks_per_tile
    block_start_z = tz * blocks_per_tile

    # Full-res pixel for block (bx, bz):
    # pix_x = (bx - min_cx * 16) * (full_w / ((max_cx - min_cx + 1) * 16))
    # But full_w = (max_cx - min_cx + 1) * 256, so full_w / chunks = 256
    # And 256 px / 16 blocks = 16 px per block
    # pix_x = (bx - min_cx * 16) * 16
    pix_start_x = (block_start_x - min_cx * 16) * 16
    pix_start_z = (block_start_z - min_cz * 16) * 16
    pix_size = blocks_per_tile * 16  # pixels at full res

    # Map to overview pixels
    ov_px_start_x = pix_start_x / scale_to_full_x
    ov_px_start_z = pix_start_z / scale_to_full_y
    ov_px_size = pix_size / scale_to_full_x  # same for y since aspect ratio preserved

    # Clamp to overview bounds
    ov_px_start_x = max(0.0, min(ov_w - 1.0, ov_px_start_x))
    ov_px_start_z = max(0.0, min(ov_h - 1.0, ov_px_start_z))
    ov_px_end_x = min(ov_w, ov_px_start_x + ov_px_size)
    ov_px_end_z = min(ov_h, ov_px_start_z + ov_px_size)

    if ov_px_end_x - ov_px_start_x < 1 or ov_px_end_z - ov_px_start_z < 1:
        return None

    region = ov_img.crop((ov_px_start_x, ov_px_start_z, ov_px_end_x, ov_px_end_z))
    region = region.resize((256, 256), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    try:
        region.save(buf, format="PNG", compress_level=6)
    finally:
        region.close()
    data = buf.getvalue()
    _write_overview_tile(cache_dir, cache_key, data)
    _cache_overview_tile(cache_key, data)
    return data


def invalidate_overview(cache_dir: Path | None = None):
    """Mark the overview stale without deleting the last usable image.

    A dirty marker survives restarts so a stale persisted overview is never
    served after new tiles arrived.
    """
    global _overview_dirty, _overview_dirty_at
    _overview_dirty = True
    _overview_dirty_at = time.monotonic()
    _overview_tile_cache.clear()

    target = cache_dir if cache_dir is not None else _DATA / ".map_cache"
    try:
        target.mkdir(parents=True, exist_ok=True)
        (target / _OVERVIEW_DIRTY_FILE).touch()
    except OSError as exc:
        logger.warning("Failed to mark overview cache dirty: %s", exc)


@router.get("/admin/map", response_class=HTMLResponse)
async def map_viewer(request: Request):
    """Serve map viewer HTML page."""
    return templates.TemplateResponse(request, "map.html")


@router.get("/admin/map/regions")
async def map_regions(
    limit: int = Query(5000, ge=1, le=50000),
    offset: int = Query(0, ge=0),
    min_x: int | None = Query(None),
    max_x: int | None = Query(None),
    min_z: int | None = Query(None),
    max_z: int | None = Query(None),
):
    """Return a bounded, cached page of region batch statuses."""
    from db import Batch, get_db_session
    from sqlalchemy import func, select

    cache_key = (limit, offset, min_x, max_x, min_z, max_z)
    now = time.monotonic()
    cached = _regions_cache.get(cache_key)
    if cached is not None and now - cached[0] < _REGIONS_CACHE_TTL:
        return JSONResponse(cached[1], headers={"Cache-Control": "public, max-age=5"})

    filters = []
    if min_x is not None:
        filters.append(Batch.region_x >= min_x)
    if max_x is not None:
        filters.append(Batch.region_x <= max_x)
    if min_z is not None:
        filters.append(Batch.region_z >= min_z)
    if max_z is not None:
        filters.append(Batch.region_z <= max_z)

    try:
        async with get_db_session() as session:
            total = (await session.execute(select(func.count(Batch.id)).where(*filters))).scalar() or 0
            result = await session.execute(
                select(Batch.region_x, Batch.region_z, Batch.status)
                .where(*filters)
                .order_by(Batch.id)
                .limit(limit)
                .offset(offset)
            )
            rows = result.all()
        regions = [{"region_x": r.region_x, "region_z": r.region_z, "status": r.status} for r in rows]
        payload = {
            "regions": regions,
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(regions) < total,
        }
    except Exception:
        payload = {"regions": [], "total": 0, "limit": limit, "offset": offset, "has_more": False}

    _regions_cache[cache_key] = (now, payload)
    if len(_regions_cache) > _REGIONS_CACHE_MAX:
        oldest = min(_regions_cache, key=lambda key: _regions_cache[key][0])
        _regions_cache.pop(oldest, None)

    return JSONResponse(payload, headers={"Cache-Control": "public, max-age=5"})


@router.get("/admin/map/tile/{zoom}/{x}/{y}.png")
async def map_tile(zoom: int, x: int, y: int):
    """Serve map tile PNG for given zoom level and coords."""
    if zoom < 0 or zoom > 5:
        raise HTTPException(status_code=400, detail="Invalid zoom")

    mg = _init_map_generator()
    cache_dir = Path(mg["config"].tile_cache_dir)

    # Zoom 5: serve directly from cache, rendering from the region file on miss
    if zoom == 5:
        png = mg["cache"].get_tile_png(x, y)
        region_path = _region_path(mg, x, y)
        if png is None and mg.get("tiler") and region_path.exists():
            rendered, terrain = await to_thread.run_sync(mg["tiler"].render_chunk, str(region_path), x, y)
            if rendered:
                mg["cache"].set_tile_png(x, y, rendered)
                if terrain:
                    mg["cache"].set_hover_data(
                        x,
                        y,
                        {
                            "chunk": {"x": x, "z": y},
                            "terrain": terrain,
                            "metadata": mg["hover"]._compute_metadata(terrain),
                        },
                    )
                invalidate_overview(cache_dir)
                png = rendered
        if png is None:
            raise HTTPException(status_code=404, detail="Tile not found (client must generate)")
        return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})

    # Zoom 0-4: extract correct sub-region from overview
    tile_png = _extract_tile_from_overview(zoom, x, y, cache_dir)
    if tile_png is None:
        raise HTTPException(status_code=404, detail="No tiles available for overview")
    return Response(content=tile_png, media_type="image/png", headers={"Cache-Control": "public, max-age=600"})


@router.get("/admin/map/hover/{chunk_x}/{chunk_z}")
async def map_hover_data(chunk_x: int, chunk_z: int):
    """Return cached hover/terrain data for a chunk."""
    mg = _init_map_generator()
    cached = mg["cache"].get_hover_data(chunk_x, chunk_z)
    if cached:
        return JSONResponse(cached)
    if mg.get("hover"):
        result = await to_thread.run_sync(mg["hover"].get_hover_data, chunk_x, chunk_z)
        if "error" not in result:
            return JSONResponse(result)
    raise HTTPException(status_code=404, detail="Hover data not found (client must generate)")


@router.get("/admin/map/hover/{chunk_x}/{chunk_z}/{local_x}/{local_z}")
async def map_hover_pixel(chunk_x: int, chunk_z: int, local_x: int, local_z: int):
    """Return block-level hover data for a specific pixel within a chunk."""
    if not (0 <= local_x < 16 and 0 <= local_z < 16):
        raise HTTPException(status_code=400, detail="Invalid local coords")
    mg = _init_map_generator()
    if mg.get("hover"):
        result = await to_thread.run_sync(
            mg["hover"].get_block_at_pixel,
            chunk_x,
            chunk_z,
            local_x,
            local_z,
        )
        if "error" not in result:
            return JSONResponse(result)
    raise HTTPException(status_code=404, detail="Hover data not found (client must generate)")
