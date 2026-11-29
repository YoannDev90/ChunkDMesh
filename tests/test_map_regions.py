"""Tests for paginated and cached map region overlays."""

import pytest
from db import Batch, Client, Task, Validation, World, get_db_session, init_db
from fastapi.testclient import TestClient
from sqlalchemy import delete


@pytest.fixture(autouse=True)
async def clean_db():
    from routes import map as map_routes

    map_routes._regions_cache.clear()
    await init_db()
    async with get_db_session() as session:
        await session.execute(delete(Validation))
        await session.execute(delete(Batch))
        await session.execute(delete(Task))
        await session.execute(delete(World))
        await session.execute(delete(Client))
        await session.commit()
    yield
    map_routes._regions_cache.clear()
    async with get_db_session() as session:
        await session.execute(delete(Validation))
        await session.execute(delete(Batch))
        await session.execute(delete(Task))
        await session.execute(delete(World))
        await session.execute(delete(Client))
        await session.commit()


@pytest.fixture
def api_client():
    from api import app

    return TestClient(app)


async def _seed_regions() -> None:
    async with get_db_session() as session:
        world = World(name="regions-world", seed=1)
        client = Client(token="regions-client")
        session.add_all([world, client])
        await session.flush()
        statuses = ["pending", "completed", "validated", "assigned", "working"]
        for index, status in enumerate(statuses):
            session.add(
                Batch(
                    world_id=world.id,
                    region_x=index,
                    region_z=0,
                    status=status,
                    assigned_to=client.id if status in ("assigned", "working") else None,
                    assignment_slot=0,
                )
            )
        await session.commit()


async def test_regions_are_paginated(api_client):
    await _seed_regions()

    resp = api_client.get("/admin/map/regions?limit=2&offset=0")

    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 5
    assert len(body["regions"]) == 2
    assert body["has_more"] is True
    assert resp.headers["cache-control"] == "public, max-age=5"

    last = api_client.get("/admin/map/regions?limit=2&offset=4").json()
    assert len(last["regions"]) == 1
    assert last["has_more"] is False


async def test_regions_support_bounds(api_client):
    await _seed_regions()

    body = api_client.get("/admin/map/regions?min_x=2&max_x=3").json()

    assert body["total"] == 2
    assert {region["region_x"] for region in body["regions"]} == {2, 3}


async def test_regions_are_cached(api_client, monkeypatch):
    await _seed_regions()
    url = "/admin/map/regions?limit=2&offset=0"
    first = api_client.get(url)

    import db

    def explode():
        raise RuntimeError("database should not be queried on a cache hit")

    monkeypatch.setattr(db, "get_db_session", explode)
    second = api_client.get(url)

    assert second.json() == first.json()
