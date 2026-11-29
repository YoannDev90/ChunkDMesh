"""Tests for atomic task assignment."""

import asyncio

import pytest
import tasker
from db import Batch, Client, Task, Validation, World, get_db_session, init_db
from sqlalchemy import delete, select


class FakeConfig:
    world_name = "test-world"
    seed = 1
    minecraft_version = "1.20.4"
    minecraft_loader = "fabric"
    verification = False
    radius = 8
    shape = "square"
    center = None

    async def validate(self):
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


async def _create_clients(count: int, power_score=None, benchmark_score=None) -> list[int]:
    async with get_db_session() as session:
        clients = [
            Client(token=f"client-{i}", power_score=power_score, benchmark_score=benchmark_score) for i in range(count)
        ]
        session.add_all(clients)
        await session.commit()
        return [c.id for c in clients]


async def _create_tasks(coords: list[tuple[int, int]]) -> None:
    async with get_db_session() as session:
        world = World(name="test-world", seed=1)
        session.add(world)
        await session.flush()
        session.add_all([Task(world_id=world.id, region_x=x, region_z=z) for x, z in coords])
        await session.commit()


async def test_concurrent_claims_are_distinct(monkeypatch):
    monkeypatch.setattr(tasker, "Config", lambda *a, **k: FakeConfig())
    await _create_tasks([(0, 0), (1, 0)])
    clients = await _create_clients(2)

    results = await asyncio.gather(*[tasker.attribute_tasks_to_client(c) for c in clients])

    regions = [tuple(result[1][0]) for result in results]
    assert len(set(regions)) == 2

    async with get_db_session() as session:
        batches = (await session.execute(select(Batch))).scalars().all()
    assert len(batches) == 2
    assert len({(b.region_x, b.region_z) for b in batches}) == 2


async def test_verification_slots_share_the_region(monkeypatch):
    class VerificationConfig(FakeConfig):
        verification = True

    monkeypatch.setattr(tasker, "Config", lambda *a, **k: VerificationConfig())
    await _create_tasks([(0, 0)])
    clients = await _create_clients(2)

    results = await asyncio.gather(*[tasker.attribute_tasks_to_client(c) for c in clients])

    assert [tuple(result[1][0]) for result in results] == [(0, 0), (0, 0)]

    async with get_db_session() as session:
        batches = (await session.execute(select(Batch))).scalars().all()
    assert {b.assignment_slot for b in batches} == {0, 1}


async def test_claim_moves_to_next_task_when_slots_are_full(monkeypatch):
    class VerificationConfig(FakeConfig):
        verification = True

    monkeypatch.setattr(tasker, "Config", lambda *a, **k: VerificationConfig())
    await _create_tasks([(0, 0), (1, 0)])
    clients = await _create_clients(3)

    results = await asyncio.gather(*[tasker.attribute_tasks_to_client(c) for c in clients])

    regions = [tuple(result[1][0]) for result in results]
    assert regions.count((0, 0)) == 2
    assert regions.count((1, 0)) == 1


async def test_fill_tasks_offsets_by_configured_center():
    class CenterConfig:
        world_name = "test-world"
        seed = 1
        minecraft_version = "1.20.4"
        minecraft_loader = "fabric"
        radius = 16
        shape = "circle"
        center = [1024.0, -512.0]

    await tasker.fill_tasks_table(CenterConfig())

    async with get_db_session() as session:
        tasks = (await session.execute(select(Task))).scalars().all()
    coords = [(t.region_x, t.region_z) for t in tasks]
    assert (2, -1) in coords
    assert (0, 0) not in coords


async def test_client_cannot_hold_two_active_batches(monkeypatch):
    monkeypatch.setattr(tasker, "Config", lambda *a, **k: FakeConfig())
    await _create_tasks([(0, 0)])
    (client_id,) = await _create_clients(1)

    await tasker.attribute_tasks_to_client(client_id)

    with pytest.raises(ValueError, match="No available tasks"):
        await tasker.attribute_tasks_to_client(client_id)


async def test_retry_count_carries_and_failed_region_is_not_reclaimed(monkeypatch):
    monkeypatch.setattr(tasker, "Config", lambda *a, **k: FakeConfig())
    await _create_tasks([(0, 0)])
    (client_id,) = await _create_clients(1)

    first_batch, _ = await tasker.attribute_tasks_to_client(client_id)
    async with get_db_session() as session:
        batch = await session.get(Batch, first_batch)
        batch.status = "pending"
        batch.assigned_to = None
        batch.retry_count = 2
        await session.commit()

    second_batch, _ = await tasker.attribute_tasks_to_client(client_id)
    async with get_db_session() as session:
        batch = await session.get(Batch, second_batch)
        assert batch.retry_count == 2
        batch.status = "failed"
        batch.assigned_to = None
        await session.commit()

    with pytest.raises(ValueError, match="No available tasks"):
        await tasker.attribute_tasks_to_client(client_id)


async def test_tasks_are_scoped_per_world(monkeypatch):
    class OtherWorld(FakeConfig):
        world_name = "other-world"

    await tasker.fill_tasks_table(FakeConfig())
    await tasker.fill_tasks_table(OtherWorld())

    async with get_db_session() as session:
        worlds = {w.name: w.id for w in (await session.execute(select(World))).scalars()}
        task_worlds = {t.world_id for t in (await session.execute(select(Task))).scalars()}
    assert task_worlds == set(worlds.values())

    monkeypatch.setattr(tasker, "Config", lambda: OtherWorld())
    (client_id,) = await _create_clients(1)
    _, region = await tasker.attribute_tasks_to_client(client_id)
    async with get_db_session() as session:
        batch = (await session.execute(select(Batch))).scalar_one()
    assert batch.world_id == worlds["other-world"]
    assert region[0][0] == 0


def test_active_batch_limit_uses_scores():
    assert tasker.active_batch_limit(None, None) == 1
    assert tasker.active_batch_limit(10.0, None) == 2
    assert tasker.active_batch_limit(100.0, None) == 3
    assert tasker.active_batch_limit(0.0, 10.0) == 2
    assert tasker.active_batch_limit(0.0, 100.0) == 3


async def test_high_benchmark_client_can_hold_two_batches(monkeypatch):
    monkeypatch.setattr(tasker, "Config", lambda *a, **k: FakeConfig())
    await _create_tasks([(0, 0), (1, 0)])
    (client_id,) = await _create_clients(1, benchmark_score=25.0)

    first, _ = await tasker.attribute_tasks_to_client(client_id)
    second, _ = await tasker.attribute_tasks_to_client(client_id)

    assert first != second
    async with get_db_session() as session:
        batches = (await session.execute(select(Batch).where(Batch.assigned_to == client_id))).scalars().all()
    assert len(batches) == 2


async def test_high_power_client_can_hold_two_batches(monkeypatch):
    monkeypatch.setattr(tasker, "Config", lambda *a, **k: FakeConfig())
    await _create_tasks([(0, 0), (1, 0)])
    (client_id,) = await _create_clients(1, power_score=10.0)

    await tasker.attribute_tasks_to_client(client_id)
    await tasker.attribute_tasks_to_client(client_id)

    async with get_db_session() as session:
        batches = (await session.execute(select(Batch).where(Batch.assigned_to == client_id))).scalars().all()
    assert len(batches) == 2
