"""Tests for the max_clients login guard."""

import datetime

import pytest
from db import Client, get_db_session, init_db
from fastapi.testclient import TestClient
from sqlalchemy import delete

_SECRET = "test-secret-key-with-at-least-32-bytes"


class FakeConfig:
    max_clients = 1


@pytest.fixture(autouse=True)
async def clean_db():
    from routes import auth

    auth._login_attempts.clear()
    await init_db()
    async with get_db_session() as session:
        await session.execute(delete(Client))
        await session.commit()
    yield
    async with get_db_session() as session:
        await session.execute(delete(Client))
        await session.commit()


@pytest.fixture
def client(monkeypatch):
    from routes import auth

    monkeypatch.setattr(auth, "_secret_key_cache", _SECRET)
    monkeypatch.setattr(auth, "Config", lambda: FakeConfig())

    from api import app

    return TestClient(app)


def test_login_rejects_when_capacity_is_reached(client):
    async def seed():
        async with get_db_session() as session:
            session.add(Client(token=None, last_seen=datetime.datetime.now(datetime.timezone.utc)))
            await session.commit()

    import asyncio

    asyncio.run(seed())

    resp = client.post("/auth/login", json={"power_score": 1.0})

    assert resp.status_code == 429


def test_login_rate_limit_rejects_repeated_attempts(monkeypatch):
    from routes import auth

    class HighCapacity:
        max_clients = 10

    monkeypatch.setattr(auth, "Config", lambda: HighCapacity())
    monkeypatch.setattr(auth, "LOGIN_RATE_LIMIT_PER_MINUTE", 2)

    from api import app
    from fastapi.testclient import TestClient

    client = TestClient(app)
    assert client.post("/auth/login", json={"power_score": 1.0}).status_code == 200
    assert client.post("/auth/login", json={"power_score": 1.0}).status_code == 200
    resp = client.post("/auth/login", json={"power_score": 1.0})
    assert resp.status_code == 429
    assert "Too many" in resp.json()["detail"]
