"""Tests for admin pause/resume and maintenance controls."""

import datetime

import jwt
import pytest
from db import Batch, Client, Task, Validation, World, get_db_session, init_db
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

_SECRET = "test-secret-key-with-at-least-32-bytes"
_ADMIN = "test-admin-token"


class FakeConfig:
    world_name = "controls-world"
    verification = False
    dimension = "overworld"


@pytest.fixture(autouse=True)
async def clean_db(monkeypatch):
    monkeypatch.setenv("CHUNKDMESH_ADMIN_TOKEN", _ADMIN)
    from routes import auth

    monkeypatch.setattr(auth, "_secret_key_cache", _SECRET)
    from state import server_state

    server_state.set_paused(False)
    await init_db()
    async with get_db_session() as session:
        await session.execute(delete(Validation))
        await session.execute(delete(Batch))
        await session.execute(delete(Task))
        await session.execute(delete(World))
        await session.execute(delete(Client))
        await session.commit()
    yield
    server_state.set_paused(False)


@pytest.fixture
def api_client():
    from api import app

    return TestClient(app)


def _headers() -> dict:
    return {"Authorization": f"Bearer {_ADMIN}"}


def _client_token(client_id: int) -> str:
    return jwt.encode(
        {
            "client_id": client_id,
            "exp": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1),
        },
        _SECRET,
        algorithm="HS256",
    )


async def test_pause_blocks_new_batches(api_client):
    resp = api_client.post("/admin/pause", headers=_headers())
    assert resp.status_code == 200

    batch = api_client.get("/tasks/batch", headers={"Authorization": f"Bearer {_client_token(1)}"})
    assert batch.status_code == 503
    assert "paused" in batch.json()["detail"]

    assert api_client.post("/admin/resume", headers=_headers()).status_code == 200
    from state import server_state

    assert server_state.snapshot().paused is False


async def test_requeue_failed_batches(api_client, monkeypatch):
    from routes import admin

    monkeypatch.setattr(admin, "Config", lambda: FakeConfig())
    async with get_db_session() as session:
        world = World(name="controls-world", seed=1)
        session.add(world)
        await session.flush()
        session.add_all(
            [
                Batch(world_id=world.id, region_x=0, region_z=0, status="failed", retry_count=3),
                Batch(world_id=world.id, region_x=1, region_z=0, status="hash_error", retry_count=1),
                Batch(world_id=world.id, region_x=2, region_z=0, status="completed", retry_count=0),
            ]
        )
        await session.commit()

    resp = api_client.post("/admin/requeue-failed", headers=_headers())

    assert resp.status_code == 200
    assert resp.json()["count"] == 2
    async with get_db_session() as session:
        rows = (await session.execute(select(Batch.status, Batch.retry_count))).all()
    assert sorted(rows) == [("completed", 0), ("pending", 0), ("pending", 0)]


async def test_reset_tasks_requires_confirmation(api_client, monkeypatch):
    from routes import admin

    called = []

    async def fake_fill(config):
        called.append(config)

    monkeypatch.setattr(admin, "fill_tasks_table", fake_fill)
    monkeypatch.setattr(admin, "Config", lambda: FakeConfig())

    assert api_client.post("/admin/tasks/reset", headers=_headers(), json={}).status_code == 400
    assert called == []

    assert api_client.post("/admin/tasks/reset", headers=_headers(), json={"confirm": "RESET"}).status_code == 200
    assert len(called) == 1
    async with get_db_session() as session:
        assert (await session.execute(select(func.count(Batch.id)))).scalar() == 0
        assert (await session.execute(select(func.count(Task.id)))).scalar() == 0


async def test_compact_and_delete_archive(api_client, monkeypatch):
    from routes import admin

    monkeypatch.setattr(admin, "Config", lambda: FakeConfig())

    class FakeStorage:
        def compact_blobs(self):
            return {"removed": 2, "freed_mb": 1.5}

    class FakeExport:
        def __init__(self, *args, **kwargs):
            pass

        def delete_archive(self, name):
            return name == "old.tar.gz"

    monkeypatch.setattr(admin, "ChunkStorage", FakeStorage)
    monkeypatch.setattr(admin, "ExportManager", FakeExport)

    compact = api_client.post("/admin/compact", headers=_headers())
    assert compact.status_code == 200
    assert compact.json()["removed"] == 2

    deleted = api_client.delete("/admin/archives/old.tar.gz", headers=_headers())
    assert deleted.status_code == 200
    assert api_client.delete("/admin/archives/missing.tar.gz", headers=_headers()).status_code == 404


def test_admin_reads_require_token(api_client):
    assert api_client.get("/admin/project").status_code == 401
    resp = api_client.get("/admin/project", headers=_headers())
    assert resp.status_code == 200
    assert resp.json()["paused"] is False


def test_list_worlds(api_client):
    import asyncio

    async def seed():
        async with get_db_session() as session:
            world = World(name="controls-world", seed=7)
            session.add(world)
            await session.flush()
            session.add(Batch(world_id=world.id, region_x=0, region_z=0, status="pending"))
            await session.commit()

    asyncio.run(seed())
    resp = api_client.get("/admin/worlds", headers=_headers())
    assert resp.status_code == 200
    assert resp.json()["worlds"][0]["name"] == "controls-world"
    assert resp.json()["worlds"][0]["batches"] == 1


async def test_cancel_and_retry_batch(api_client):
    async def seed():
        async with get_db_session() as session:
            world = World(name="controls-world", seed=1)
            session.add(world)
            await session.flush()
            batch = Batch(world_id=world.id, region_x=0, region_z=0, status="working")
            session.add(batch)
            await session.commit()
            return batch.id

    batch_id = await seed()
    assert api_client.post(f"/admin/batches/{batch_id}/cancel", headers=_headers()).status_code == 200
    assert api_client.post(f"/admin/batches/{batch_id}/cancel", headers=_headers()).status_code == 404
    assert api_client.post(f"/admin/batches/{batch_id}/retry", headers=_headers()).status_code == 200

    async with get_db_session() as session:
        batch = (await session.execute(select(Batch).where(Batch.id == batch_id))).scalar_one()
    assert batch.status == "pending"
    assert batch.retry_count == 0
