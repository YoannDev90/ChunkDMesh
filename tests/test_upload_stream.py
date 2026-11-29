"""Tests for streaming and legacy .mca uploads."""

import datetime
import hashlib
import zlib

import jwt
import pytest
import zstd
from db import Batch, Client, Task, Validation, World, get_db_session, init_db
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from storage_manager import ChunkStorage

_SECRET = "test-secret-key-with-at-least-32-bytes"


@pytest.fixture(autouse=True)
async def clean_db():
    await init_db()
    async with get_db_session() as session:
        await session.execute(delete(Validation))
        await session.execute(delete(Batch))
        await session.execute(delete(Task))
        await session.execute(delete(World))
        await session.execute(delete(Client))
        await session.commit()
    yield
    async with get_db_session() as session:
        await session.execute(delete(Validation))
        await session.execute(delete(Batch))
        await session.execute(delete(Task))
        await session.execute(delete(World))
        await session.execute(delete(Client))
        await session.commit()


@pytest.fixture(autouse=True)
def auth_secret(monkeypatch):
    from routes import auth

    monkeypatch.setattr(auth, "_secret_key_cache", _SECRET)


@pytest.fixture
def api_client():
    from api import app

    return TestClient(app)


def _token(client_id: int) -> str:
    return jwt.encode(
        {
            "client_id": client_id,
            "exp": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1),
        },
        _SECRET,
        algorithm="HS256",
    )


async def _seed_batch() -> tuple[int, int]:
    async with get_db_session() as session:
        world = World(name="upload-world", seed=1)
        client = Client(token="upload-client")
        session.add_all([world, client])
        await session.flush()
        batch = Batch(
            world_id=world.id,
            region_x=0,
            region_z=0,
            status="assigned",
            assigned_to=client.id,
            assignment_slot=0,
        )
        session.add(batch)
        await session.commit()
        return batch.id, client.id


async def _upload_headers(client_id: int, **extra) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {_token(client_id)}",
        "X-Filename": "r.0.0.mca",
        **extra,
    }


async def test_streamed_identity_upload(api_client, monkeypatch, tmp_path):
    from routes import tasks

    monkeypatch.setattr(tasks, "ChunkStorage", lambda: ChunkStorage(tmp_path))
    batch_id, client_id = await _seed_batch()
    data = b"region-data" * 200_000

    resp = api_client.put(
        f"/tasks/upload/{batch_id}",
        content=data,
        headers=await _upload_headers(client_id, **{"X-Content-Encoding": "identity"}),
    )

    assert resp.status_code == 200
    assert resp.json()["hash"] == hashlib.sha256(data).hexdigest()
    assert (tmp_path / "r.0.0.mca").read_bytes() == data

    async with get_db_session() as session:
        validation = (await session.execute(select(Validation))).scalar_one()
        batch = (await session.execute(select(Batch).where(Batch.id == batch_id))).scalar_one()
    assert validation.file_hash == hashlib.sha256(data).hexdigest()
    assert batch.status == "working"


async def test_legacy_zstd_upload_still_works(api_client, monkeypatch, tmp_path):
    from routes import tasks

    monkeypatch.setattr(tasks, "ChunkStorage", lambda: ChunkStorage(tmp_path))
    batch_id, client_id = await _seed_batch()
    data = b"legacy-region"

    resp = api_client.put(
        f"/tasks/upload/{batch_id}",
        content=zstd.compress(data),
        headers=await _upload_headers(client_id),
    )

    assert resp.status_code == 200
    assert (tmp_path / "r.0.0.mca").read_bytes() == data


async def test_zlib_upload(api_client, monkeypatch, tmp_path):
    from routes import tasks

    monkeypatch.setattr(tasks, "ChunkStorage", lambda: ChunkStorage(tmp_path))
    batch_id, client_id = await _seed_batch()
    data = b"zlib-region" * 1000

    resp = api_client.put(
        f"/tasks/upload/{batch_id}",
        content=zlib.compress(data),
        headers=await _upload_headers(client_id, **{"X-Content-Encoding": "zlib"}),
    )

    assert resp.status_code == 200
    assert resp.json()["hash"] == hashlib.sha256(data).hexdigest()
    assert (tmp_path / "r.0.0.mca").read_bytes() == data


async def test_unsupported_encoding_is_rejected(api_client, monkeypatch, tmp_path):
    from routes import tasks

    monkeypatch.setattr(tasks, "ChunkStorage", lambda: ChunkStorage(tmp_path))
    batch_id, client_id = await _seed_batch()

    resp = api_client.put(
        f"/tasks/upload/{batch_id}",
        content=b"data",
        headers=await _upload_headers(client_id, **{"X-Content-Encoding": "brotli"}),
    )

    assert resp.status_code == 415


async def test_raw_encoding_is_streamed(api_client, monkeypatch, tmp_path):
    from routes import tasks

    monkeypatch.setattr(tasks, "ChunkStorage", lambda: ChunkStorage(tmp_path))
    batch_id, client_id = await _seed_batch()
    data = b"raw-region" * 1000

    resp = api_client.put(
        f"/tasks/upload/{batch_id}",
        content=data,
        headers=await _upload_headers(client_id, **{"X-Content-Encoding": "raw"}),
    )

    assert resp.status_code == 200
    assert (tmp_path / "r.0.0.mca").read_bytes() == data
