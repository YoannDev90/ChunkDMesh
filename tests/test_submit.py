"""Tests for the batched task submission transaction."""

import datetime

import jwt
import pytest
from db import Batch, Client, Task, Validation, World, get_db_session, init_db
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

_SECRET = "test-secret-key-with-at-least-32-bytes"


class FakeStorage:
    def __init__(self):
        self.hashes = {}

    def get_mca_hash(self, filename):
        return self.hashes.get(filename)

    def get_mca_path(self, filename):
        return None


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


async def _seed(verification: bool, with_validations: bool) -> tuple[int, int]:
    async with get_db_session() as session:
        world = World(name="test-world", seed=1)
        client_a = Client(token="token-a")
        client_b = Client(token="token-b")
        session.add_all([world, client_a, client_b])
        await session.flush()

        batch_a = Batch(
            world_id=world.id,
            region_x=0,
            region_z=0,
            status="completed" if verification else "pending",
            assigned_to=client_a.id,
            assignment_slot=0,
        )
        batch_b = Batch(
            world_id=world.id,
            region_x=0,
            region_z=0,
            status="working",
            assigned_to=client_b.id,
            assignment_slot=1,
        )
        session.add_all([batch_a, batch_b])
        await session.flush()

        if with_validations:
            session.add_all(
                [
                    Validation(
                        batch_id=batch_a.id,
                        client_id=client_a.id,
                        file_hash="abc",
                        storage_path="r.0.0.mca",
                    ),
                    Validation(
                        batch_id=batch_b.id,
                        client_id=client_b.id,
                        file_hash="abc",
                        storage_path="r.0.0.mca",
                    ),
                ]
            )

        await session.commit()
        return batch_b.id, client_b.id


async def test_submit_completes_in_one_transaction(api_client, monkeypatch):
    from routes import tasks

    fake = FakeStorage()
    fake.hashes["r.0.0.mca"] = "abc"
    monkeypatch.setattr(tasks, "ChunkStorage", lambda: fake)
    monkeypatch.setattr(tasks, "create_storage_from_env", lambda: None)

    class FakeConfig:
        verification = False

    monkeypatch.setattr(tasks, "Config", lambda: FakeConfig())

    batch_id, client_id = await _seed(verification=False, with_validations=False)
    resp = api_client.post(
        "/tasks/submit",
        json={"batch_id": batch_id, "chunk_hashes": {"r.0.0.mca": "abc"}},
        headers={"Authorization": f"Bearer {_token(client_id)}"},
    )

    assert resp.status_code == 200
    assert resp.json()["status"] == "completed"


async def test_submit_validates_matching_redundant_batches(api_client, monkeypatch):
    from routes import tasks

    monkeypatch.setattr(tasks, "ChunkStorage", lambda: FakeStorage())
    monkeypatch.setattr(tasks, "create_storage_from_env", lambda: None)

    class FakeConfig:
        verification = True

    monkeypatch.setattr(tasks, "Config", lambda: FakeConfig())

    batch_id, client_id = await _seed(verification=True, with_validations=True)
    resp = api_client.post(
        "/tasks/submit",
        json={"batch_id": batch_id, "chunk_hashes": {"r.0.0.mca": "abc"}},
        headers={"Authorization": f"Bearer {_token(client_id)}"},
    )

    assert resp.status_code == 200
    assert resp.json()["status"] == "validated"
    assert await _batch_statuses() == ["validated", "validated"]


async def _batch_statuses() -> list[str]:
    async with get_db_session() as session:
        rows = (await session.execute(select(Batch.status))).scalars().all()
    return list(rows)
