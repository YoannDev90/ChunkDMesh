"""Tests for the max_clients login guard."""

import datetime

import pytest
from db import Client, get_db_session, init_db
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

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


def test_login_requires_configured_invite_token(monkeypatch):
    from routes import auth

    class HighCapacity:
        max_clients = 10

    monkeypatch.setattr(auth, "Config", lambda: HighCapacity())
    monkeypatch.setenv("CHUNKDMESH_INVITE_TOKEN", "open-sesame")

    from api import app
    from fastapi.testclient import TestClient

    client = TestClient(app)
    assert client.post("/auth/login", json={"power_score": 1.0}).status_code == 403
    assert client.post("/auth/login", json={"power_score": 1.0, "invite_token": "wrong"}).status_code == 403
    assert client.post("/auth/login", json={"power_score": 1.0, "invite_token": "open-sesame"}).status_code == 200


def test_login_without_invite_configuration_accepts_anonymous(monkeypatch):
    from routes import auth

    class HighCapacity:
        max_clients = 10

    monkeypatch.setattr(auth, "Config", lambda: HighCapacity())
    monkeypatch.delenv("CHUNKDMESH_INVITE_TOKEN", raising=False)

    from api import app
    from fastapi.testclient import TestClient

    assert TestClient(app).post("/auth/login", json={"power_score": 1.0}).status_code == 200


def test_heartbeat_refreshes_last_seen(client):
    import asyncio

    resp = client.post("/auth/login", json={"power_score": 1.0})
    assert resp.status_code == 200
    token = resp.json()["token"]

    async def age_client():
        async with get_db_session() as session:
            client_row = (await session.execute(select(Client))).scalar_one()
            client_row.last_seen = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)
            await session.commit()

    asyncio.run(age_client())

    assert client.post("/heartbeat", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    async def last_seen():
        async with get_db_session() as session:
            return (await session.execute(select(Client.last_seen))).scalar_one()

    refreshed = asyncio.run(last_seen()).replace(tzinfo=None)
    assert datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - refreshed < datetime.timedelta(minutes=1)
