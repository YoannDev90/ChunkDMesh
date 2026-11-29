"""Tests for client-reported task failures and retry limits."""

import datetime

import jwt
import pytest
from db import Batch, Client, Task, Validation, World, get_db_session, init_db
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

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


async def _seed_batch(retry_count: int = 0) -> tuple[int, int]:
    async with get_db_session() as session:
        world = World(name="failure-world", seed=1)
        client = Client(token="failure-client")
        session.add_all([world, client])
        await session.flush()
        batch = Batch(
            world_id=world.id,
            region_x=0,
            region_z=0,
            status="working",
            assigned_to=client.id,
            retry_count=retry_count,
        )
        session.add(batch)
        await session.commit()
        return batch.id, client.id


async def test_fail_requeues_batch(api_client):
    batch_id, client_id = await _seed_batch()

    resp = api_client.post(
        "/tasks/fail",
        json={"batch_id": batch_id, "reason": "generation timeout"},
        headers={"Authorization": f"Bearer {_token(client_id)}"},
    )

    assert resp.status_code == 200
    assert resp.json() == {"status": "pending", "batch_id": batch_id, "retry_count": 1}
    async with get_db_session() as session:
        batch = (await session.execute(select(Batch).where(Batch.id == batch_id))).scalar_one()
    assert batch.status == "pending"
    assert batch.assigned_to is None


async def test_fail_marks_batch_failed_at_retry_limit(api_client):
    batch_id, client_id = await _seed_batch(retry_count=2)

    resp = api_client.post(
        "/tasks/fail",
        json={"batch_id": batch_id, "reason": "repeated failure"},
        headers={"Authorization": f"Bearer {_token(client_id)}"},
    )

    assert resp.status_code == 200
    assert resp.json()["status"] == "failed"


async def test_fail_rejects_wrong_client(api_client):
    batch_id, _ = await _seed_batch()

    resp = api_client.post(
        "/tasks/fail",
        json={"batch_id": batch_id},
        headers={"Authorization": f"Bearer {_token(999)}"},
    )

    assert resp.status_code == 403


async def test_fail_does_not_double_count_hash_error(api_client):
    batch_id, client_id = await _seed_batch(retry_count=1)
    async with get_db_session() as session:
        batch = await session.get(Batch, batch_id)
        batch.status = "hash_error"
        await session.commit()

    resp = api_client.post(
        "/tasks/fail",
        json={"batch_id": batch_id, "reason": "mismatch"},
        headers={"Authorization": f"Bearer {_token(client_id)}"},
    )

    assert resp.status_code == 200
    assert resp.json()["retry_count"] == 1
