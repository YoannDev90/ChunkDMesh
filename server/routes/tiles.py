"""Tile routes: upload pre-rendered PNGs, serve palette files."""

from __future__ import annotations

import json
import logging
import struct
import subprocess
import sys
from pathlib import Path

import zstd
from anyio import to_thread
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from routes.auth import verify_token

logger = logging.getLogger(__name__)

_SRV = Path(__file__).resolve().parent.parent
_DATA = _SRV.parent / "data"

router = APIRouter(prefix="/tiles", tags=["tiles"])

_ZSTD_MAX_RATIO = 16


def _write_hover(cache, chunk_x, chunk_z, terrain) -> bool:
    """Write one validated hover payload; return whether it was accepted."""
    if not isinstance(chunk_x, int) or not isinstance(chunk_z, int) or not isinstance(terrain, dict):
        return False
    cache.set_hover_data(chunk_x, chunk_z, terrain)
    return True


def _safe_decompress(body: bytes, max_decompressed: int) -> bytes:
    """Decompress zstd data with ratio-based OOM guard.

    Rejects if compressed_size * max_ratio > max_decompressed.

    Args:
        body: Raw request body (zstd-compressed or raw).
        max_decompressed: Max allowed decompressed size in bytes.

    Returns: Decompressed data.
    """
    try:
        est = len(body) * _ZSTD_MAX_RATIO
        if est > max_decompressed:
            raise HTTPException(
                status_code=413,
                detail=f"Payload too large: {len(body)} compressed would decompress to >{max_decompressed} bytes",
            )
        return zstd.decompress(body)
    except HTTPException:
        raise
    except Exception:
        return body


def _store_tile(cache, chunk_x: int, chunk_z: int, body: bytes) -> int:
    png_data = _safe_decompress(body, max_decompressed=10 * 1024 * 1024)
    cache.set_tile_png(chunk_x, chunk_z, png_data)
    return len(png_data)


def _store_tile_batch(cache, body: bytes) -> int:
    data = _safe_decompress(body, max_decompressed=500 * 1024 * 1024)
    offset = 0
    count = 0
    while offset + 12 <= len(data):
        chunk_x = struct.unpack_from("<i", data, offset)[0]
        chunk_z = struct.unpack_from("<i", data, offset + 4)[0]
        size = struct.unpack_from("<I", data, offset + 8)[0]
        offset += 12
        if offset + size > len(data):
            break
        cache.set_tile_png(chunk_x, chunk_z, data[offset : offset + size])
        offset += size
        count += 1
    return count


def _store_hover(cache, chunk_x: int, chunk_z: int, body: bytes) -> None:
    try:
        terrain = json.loads(body)
    except json.JSONDecodeError as err:
        raise HTTPException(status_code=400, detail="Invalid JSON") from err
    if not _write_hover(cache, chunk_x, chunk_z, terrain):
        raise HTTPException(status_code=400, detail="Invalid hover payload")


def _store_hover_batch(cache, body: bytes) -> int:
    data = _safe_decompress(body, max_decompressed=500 * 1024 * 1024)
    try:
        items = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError) as err:
        raise HTTPException(status_code=400, detail="Invalid JSON") from err
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="Expected a JSON list")

    count = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        if _write_hover(cache, item.get("chunk_x"), item.get("chunk_z"), item.get("terrain")):
            count += 1
    return count


def _ensure_palettes() -> bool:
    """Generate palette files if they don't exist. Returns True if all present."""
    required = ["block_colors.json", "biome_colors.json", "biome_tint_blocks.json"]
    if all((_DATA / f).exists() for f in required):
        return True

    if getattr(sys, "frozen", False):
        logger.warning("Palette files are missing from this packaged build")
        return False

    script = _SRV.parent / "scripts" / "generate_block_palette.py"
    if not script.exists():
        logger.warning("Palette generation script not found at %s", script)
        return False

    try:
        result = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode == 0:
            logger.info("Palettes generated automatically")
            return True
        logger.warning("Palette generation failed: %s", result.stderr[-300:])
    except Exception as e:
        logger.warning("Palette generation error: %s", e)
    return False


@router.put("/upload")
async def upload_tile(request: Request, token_data: dict = Depends(verify_token)):
    """Receive a pre-rendered PNG tile from a client."""
    chunk_x_header = request.headers.get("X-Chunk-X")
    chunk_z_header = request.headers.get("X-Chunk-Z")
    if chunk_x_header is None or chunk_z_header is None:
        raise HTTPException(status_code=400, detail="Missing X-Chunk-X or X-Chunk-Z header")

    try:
        chunk_x = int(chunk_x_header)
        chunk_z = int(chunk_z_header)
    except ValueError as err:
        raise HTTPException(status_code=400, detail="Invalid chunk coords") from err

    body = await request.body()

    # Store through the shared cache so disk and memory stay consistent
    from routes.map import _init_map_generator, invalidate_overview

    cache = _init_map_generator()["cache"]
    size = await to_thread.run_sync(_store_tile, cache, chunk_x, chunk_z, body)

    # Invalidate overview so it gets rebuilt with new tiles
    invalidate_overview(cache.disk_path)

    logger.info("Tile uploaded: chunk_%d_%d (%d bytes)", chunk_x, chunk_z, size)
    return JSONResponse({"status": "ok", "chunk_x": chunk_x, "chunk_z": chunk_z, "size": size})


@router.put("/upload/batch")
async def upload_tiles_batch(request: Request, token_data: dict = Depends(verify_token)):
    """Receive multiple pre-rendered PNG tiles in one request.

    Format: zstd-compressed binary with repeated 12-byte header + PNG data:
      chunk_x: i32 (4 bytes, little-endian)
      chunk_z: i32 (4 bytes, little-endian)
      size:    u32 (4 bytes, little-endian)
      png_data: size bytes
    """
    body = await request.body()

    from routes.map import _init_map_generator, invalidate_overview

    cache = _init_map_generator()["cache"]
    count = await to_thread.run_sync(_store_tile_batch, cache, body)

    # Invalidate overview once for the whole batch
    invalidate_overview(cache.disk_path)

    logger.info("Batch upload: %d tiles (%d bytes compressed)", count, len(body))
    return JSONResponse({"status": "ok", "count": count, "bytes": len(body)})


@router.put("/hover/{chunk_x}/{chunk_z}")
async def upload_hover(chunk_x: int, chunk_z: int, request: Request, token_data: dict = Depends(verify_token)):
    """Receive hover/terrain JSON data for a chunk."""
    body = await request.body()

    from routes.map import _init_map_generator

    cache = _init_map_generator()["cache"]
    await to_thread.run_sync(_store_hover, cache, chunk_x, chunk_z, body)

    logger.info("Hover data uploaded: chunk_%d_%d", chunk_x, chunk_z)
    return JSONResponse({"status": "ok", "chunk_x": chunk_x, "chunk_z": chunk_z})


@router.put("/hover/batch")
async def upload_hover_batch(request: Request, token_data: dict = Depends(verify_token)):
    """Receive hover/terrain JSON for many chunks in one request.

    Body is zstd-compressed JSON: [{"chunk_x": int, "chunk_z": int, "terrain": {...}}, ...]
    """
    body = await request.body()

    from routes.map import _init_map_generator

    cache = _init_map_generator()["cache"]
    count = await to_thread.run_sync(_store_hover_batch, cache, body)

    logger.info("Batch hover upload: %d chunks (%d bytes compressed)", count, len(body))
    return JSONResponse({"status": "ok", "count": count, "bytes": len(body)})


@router.get("/palette/{filename}")
async def serve_palette(filename: str):
    """Serve palette files to clients for local mcmap rendering."""
    allowed = {"block_colors.json", "biome_colors.json", "biome_tint_blocks.json"}
    if filename not in allowed:
        raise HTTPException(status_code=404, detail="File not found")

    path = _DATA / filename
    if not path.exists():
        _ensure_palettes()

    if not path.exists():
        raise HTTPException(status_code=404, detail="Palette not generated yet")

    return FileResponse(path, media_type="application/json")


@router.get("/palette")
async def list_palettes():
    """List available palette files."""
    files = []
    for name in ["block_colors.json", "biome_colors.json", "biome_tint_blocks.json"]:
        path = _DATA / name
        files.append({"name": name, "exists": path.exists(), "size": path.stat().st_size if path.exists() else 0})
    return JSONResponse({"palettes": files})
