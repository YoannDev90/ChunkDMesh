"""Task routes: batch assignment, chunk upload, hash submission."""

from __future__ import annotations

import hashlib
import io
import logging
import shutil
import tarfile
import tempfile
import zlib
from pathlib import Path

import zstd
from anyio import open_file, to_thread
from config import Config
from constants import MAX_STORAGE_MB, MAX_TASK_RETRIES, sanitize_filename
from db import Batch, Validation, get_db_session
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from routes.auth import verify_token
from s3_storage import create_storage_from_env
from sqlalchemy import select
from storage_manager import WORLD_META_DIR, ChunkStorage
from tasker import attribute_tasks_to_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tasks", tags=["tasks"])

_ZSTD_MAX_RATIO = 16
_MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
_MAX_METADATA_BYTES = 512 * 1024 * 1024
_MAX_METADATA_UNPACKED_BYTES = 2 * 1024 * 1024 * 1024


def _enforce_storage_quota(storage: ChunkStorage) -> None:
    """Reject uploads when the configured region-storage quota is reached."""
    if MAX_STORAGE_MB > 0 and storage.total_size_mb() >= MAX_STORAGE_MB:
        raise HTTPException(status_code=507, detail="Region storage quota exceeded")


async def _stream_to_storage(request: Request, storage: ChunkStorage, filename: str) -> tuple[str, int, int]:
    """Stream an uncompressed .mca body to disk while hashing it.

    Returns (sha256, raw_size, bytes_received).
    """
    raw_tmp = storage.temp_path(".mca.tmp")
    hasher = hashlib.sha256()
    size = 0
    try:
        async with await open_file(raw_tmp, "wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > _MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Region file too large")
                hasher.update(chunk)
                await out.write(chunk)
        sha256, raw_size = storage.write_mca_from_path(filename, raw_tmp, hasher.hexdigest(), size)
        return sha256, raw_size, size
    finally:
        raw_tmp.unlink(missing_ok=True)


def _safe_zlib_decompress(body: bytes, max_decompressed: int) -> bytes:
    """Decompress zlib data with ratio-based OOM guard."""
    if len(body) * _ZSTD_MAX_RATIO > max_decompressed:
        raise HTTPException(status_code=413, detail="Compressed payload expands too far")
    try:
        return zlib.decompress(body)
    except zlib.error as err:
        raise HTTPException(status_code=400, detail="Invalid zlib payload") from err


def _safe_decompress(body: bytes, max_decompressed: int) -> bytes:
    """Decompress zstd data with ratio-based OOM guard."""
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


class SubmitTasksRequest(BaseModel):
    """Hash submission payload for batch validation."""

    batch_id: int
    chunk_hashes: dict[str, str]


class FailTaskRequest(BaseModel):
    """Client-reported task failure payload."""

    batch_id: int
    reason: str = ""


@router.get("/batch")
async def get_batch(request: Request, token_data: dict = Depends(verify_token)):
    """Assign next available batch to requesting client."""
    from state import server_state

    if server_state.snapshot().paused:
        raise HTTPException(status_code=503, detail="Server is paused by an administrator")

    client_id = token_data.get("client_id")
    if not client_id:
        raise HTTPException(status_code=400, detail="Invalid token payload")
    try:
        batch_id, region_coords = await attribute_tasks_to_client(client_id)
    except ValueError as err:
        raise HTTPException(status_code=404, detail="No tasks available") from err
    return JSONResponse(
        {
            "batch_id": batch_id,
            "regions": [{"region_x": rx, "region_z": rz} for rx, rz in region_coords],
        }
    )


def _expected_region_filename(region_x: int, region_z: int) -> str:
    """Return the only region file a batch is allowed to upload."""
    return f"r.{region_x}.{region_z}.mca"


@router.post("/fail")
async def fail_task(fail_request: FailTaskRequest, request: Request, token_data: dict = Depends(verify_token)):
    """Requeue a batch after a client-side generation/upload failure."""
    client_id = token_data.get("client_id")
    if not client_id:
        raise HTTPException(status_code=400, detail="Invalid token payload")

    async with get_db_session() as session:
        result = await session.execute(select(Batch).where(Batch.id == fail_request.batch_id).limit(1))
        batch = result.scalar_one_or_none()
        if not batch:
            raise HTTPException(status_code=404, detail="Batch not found")
        if batch.assigned_to != client_id:
            raise HTTPException(status_code=403, detail="Batch is not assigned to this client")
        if batch.status in ("completed", "validated"):
            raise HTTPException(status_code=409, detail=f"Batch is already {batch.status}")

        if batch.status != "hash_error":
            batch.retry_count += 1
        batch.assigned_to = None
        batch.status = "failed" if batch.retry_count >= MAX_TASK_RETRIES else "pending"
        await session.commit()
        status = batch.status
        retry_count = batch.retry_count

    logger.warning(
        "batch failure: batch=%s client=%s retry=%s status=%s reason=%s",
        fail_request.batch_id,
        client_id,
        retry_count,
        status,
        fail_request.reason,
    )
    return JSONResponse({"status": status, "batch_id": fail_request.batch_id, "retry_count": retry_count})


@router.post("/submit")
async def submit_tasks(
    submit_tasks_request: SubmitTasksRequest,
    request: Request,
    token_data: dict = Depends(verify_token),
):
    """Validate the submitted hash for the batch's expected region file."""
    client_id = token_data.get("client_id")
    if not client_id:
        raise HTTPException(status_code=400, detail="Invalid token payload")

    batch_id = submit_tasks_request.batch_id
    chunk_hashes = submit_tasks_request.chunk_hashes
    if not chunk_hashes:
        raise HTTPException(status_code=400, detail="No chunk hashes submitted")

    storage = ChunkStorage()

    async with get_db_session() as session:
        batch_result = await session.execute(select(Batch).where(Batch.id == batch_id).limit(1))
        batch = batch_result.scalar_one_or_none()
        if not batch:
            raise HTTPException(status_code=404, detail="Batch not found")
        if batch.assigned_to != client_id:
            raise HTTPException(status_code=403, detail="Batch is not assigned to this client")
        if batch.status == "validated":
            raise HTTPException(status_code=409, detail="Batch is already validated")

        expected_filename = _expected_region_filename(batch.region_x, batch.region_z)
        region_x, region_z = batch.region_x, batch.region_z
        if set(chunk_hashes) != {expected_filename}:
            raise HTTPException(
                status_code=400,
                detail=f"Submission must contain exactly {expected_filename}",
            )

        declared_hash = chunk_hashes[expected_filename]
        if not declared_hash or not declared_hash.strip():
            raise HTTPException(status_code=400, detail="Empty hash submitted")

        v_result = await session.execute(
            select(Validation)
            .where(
                Validation.batch_id == batch_id,
                Validation.storage_path == expected_filename,
            )
            .order_by(Validation.id.desc())
            .limit(1)
        )
        v = v_result.scalar_one_or_none()
        actual_hash = v.file_hash if v else await to_thread.run_sync(storage.get_mca_hash, expected_filename)

        if actual_hash is None:
            raise HTTPException(status_code=400, detail=f"Region file {expected_filename} has not been uploaded")

        all_valid = actual_hash == declared_hash
        if all_valid:
            results = {expected_filename: {"status": "valid", "hash": actual_hash}}
        else:
            results = {
                expected_filename: {
                    "status": "mismatch",
                    "declared_hash": declared_hash,
                    "actual_hash": actual_hash,
                }
            }

        logger.info("hash validation: batch=%s valid=%s/%s", batch_id, int(all_valid), 1)

        if all_valid:
            batch.status = "completed"
        else:
            batch.retry_count += 1
            batch.status = "failed" if batch.retry_count >= MAX_TASK_RETRIES else "hash_error"

        config = Config()
        if config.verification and all_valid:
            other_result = await session.execute(
                select(Batch)
                .where(
                    Batch.id != batch_id,
                    Batch.world_id == batch.world_id,
                    Batch.region_x == region_x,
                    Batch.region_z == region_z,
                    Batch.status == "completed",
                )
                .limit(1)
            )
            other_batch = other_result.scalar_one_or_none()

            if other_batch:
                other_validation = await session.execute(
                    select(Validation)
                    .where(
                        Validation.batch_id == other_batch.id,
                        Validation.storage_path == expected_filename,
                    )
                    .order_by(Validation.id.desc())
                    .limit(1)
                )
                other_v = other_validation.scalar_one_or_none()
                other_hash = other_v.file_hash if other_v else None

                if other_hash and other_hash == actual_hash:
                    batch.status = "validated"
                    other_batch.status = "validated"
                    logger.info("batch validated: batch=%s other=%s", batch_id, other_batch.id)
                else:
                    for mismatched in (batch, other_batch):
                        mismatched.retry_count += 1
                        mismatched.status = "failed" if mismatched.retry_count >= MAX_TASK_RETRIES else "hash_error"
                    logger.warning("redundancy mismatch: batch=%s other=%s", batch_id, other_batch.id)

        await session.commit()
        final_status = batch.status

    if all_valid:
        s3 = create_storage_from_env()
        if s3:
            try:
                region_path = storage.get_mca_path(expected_filename)
                if region_path:
                    s3.upload_file(region_path, f"batches/{batch_id}/{expected_filename}")
                    logger.info("batch uploaded to S3: batch=%s", batch_id)
            except Exception as e:
                logger.error("S3 upload failed: batch=%s error=%s", batch_id, e)

    return JSONResponse({"status": final_status, "batch_id": batch_id, "results": results})


@router.put("/world/metadata")
async def upload_world_metadata(request: Request, token_data: dict = Depends(verify_token)):
    """Receive a tar.gz of non-region world files (level.dat, data, entities, poi, DIM*)."""
    body = await request.body()
    if len(body) > _MAX_METADATA_BYTES:
        raise HTTPException(status_code=413, detail="World metadata archive too large")

    world_name = Config().world_name
    try:
        safe_world = sanitize_filename(world_name)
    except ValueError as err:
        raise HTTPException(status_code=400, detail="Invalid world name") from err

    WORLD_META_DIR.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=".metadata-", dir=WORLD_META_DIR))
    try:
        with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as archive:
            members = archive.getmembers()
            unpacked = sum(member.size for member in members if member.isfile())
            if unpacked > _MAX_METADATA_UNPACKED_BYTES:
                raise HTTPException(status_code=413, detail="World metadata expands too large")
            for member in members:
                member_path = Path(member.name)
                if member_path.is_absolute() or ".." in member_path.parts or "region" in member_path.parts:
                    raise HTTPException(status_code=400, detail=f"Invalid metadata path: {member.name}")
                if member.issym() or member.islnk():
                    raise HTTPException(status_code=400, detail=f"Links are not allowed: {member.name}")
            if hasattr(tarfile, "data_filter"):
                archive.extractall(temp_dir, filter="data")
            else:
                archive.extractall(temp_dir)

        destination = WORLD_META_DIR / safe_world
        shutil.rmtree(destination, ignore_errors=True)
        temp_dir.replace(destination)
    except HTTPException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    except (tarfile.TarError, OSError) as err:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=f"Invalid world metadata archive: {err}") from err

    logger.info("world metadata received: world=%s files=%s bytes=%s", safe_world, len(members), len(body))
    return JSONResponse({"status": "received", "world": safe_world, "files": len(members)})


@router.put("/upload/{batch_id}")
async def upload_chunks(batch_id: int, request: Request, token_data: dict = Depends(verify_token)):
    """Receive zstd-compressed .mca chunk data from the batch's assigned client."""
    client_id = token_data.get("client_id")
    if not client_id:
        raise HTTPException(status_code=400, detail="Invalid token payload")

    raw_filename = request.headers.get("X-Filename", "r.0.0.mca")
    try:
        filename = sanitize_filename(raw_filename)
    except ValueError as err:
        raise HTTPException(status_code=400, detail="Invalid filename") from err

    if not filename.endswith(".mca"):
        raise HTTPException(status_code=400, detail="Only .mca files accepted")

    async with get_db_session() as session:
        batch_result = await session.execute(select(Batch).where(Batch.id == batch_id).limit(1))
        batch = batch_result.scalar_one_or_none()
        if not batch:
            raise HTTPException(status_code=404, detail="Batch not found")
        if batch.assigned_to != client_id:
            raise HTTPException(status_code=403, detail="Batch is not assigned to this client")
        if batch.status in ("completed", "validated"):
            raise HTTPException(status_code=409, detail=f"Batch is already {batch.status}")
        expected_filename = _expected_region_filename(batch.region_x, batch.region_z)

    if filename != expected_filename:
        raise HTTPException(
            status_code=400,
            detail=f"Batch {batch_id} expects {expected_filename}, got {filename}",
        )

    storage = ChunkStorage()
    _enforce_storage_quota(storage)
    encoding = request.headers.get("X-Content-Encoding", "").lower()
    if encoding in ("identity", "raw"):
        sha256_hash, raw_size, compressed_size = await _stream_to_storage(request, storage, filename)
    elif encoding == "zlib":
        chunk_data = await request.body()
        decompressed_data = _safe_zlib_decompress(chunk_data, max_decompressed=_MAX_UPLOAD_BYTES)
        sha256_hash, raw_size = storage.write_mca(filename, decompressed_data)
        compressed_size = len(chunk_data)
    elif encoding in ("", "zstd"):
        chunk_data = await request.body()
        decompressed_data = _safe_decompress(chunk_data, max_decompressed=_MAX_UPLOAD_BYTES)
        sha256_hash, raw_size = storage.write_mca(filename, decompressed_data)
        compressed_size = len(chunk_data)
    else:
        raise HTTPException(status_code=415, detail=f"Unsupported content encoding: {encoding}")

    async with get_db_session() as session:
        existing = await session.execute(
            select(Validation).where(
                Validation.batch_id == batch_id,
                Validation.file_hash == sha256_hash,
            )
        )
        if not existing.scalar_one_or_none():
            session.add(
                Validation(
                    batch_id=batch_id,
                    client_id=client_id,
                    file_hash=sha256_hash,
                    storage_path=filename,
                )
            )

        batch_result = await session.execute(select(Batch).where(Batch.id == batch_id).limit(1))
        batch = batch_result.scalar_one_or_none()
        if batch and batch.status in ("assigned", "hash_error"):
            batch.status = "working"
        await session.commit()

    logger.info(
        "upload: batch=%s file=%s hash=%s raw=%s compressed=%s",
        batch_id,
        filename,
        sha256_hash,
        raw_size,
        compressed_size,
    )
    return JSONResponse(
        {
            "status": "received",
            "batch_id": batch_id,
            "filename": filename,
            "hash": sha256_hash,
        }
    )
