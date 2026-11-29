"""Tests for the periodic state and dead-client maintenance helpers."""

import datetime

import pytest
from constants import HEARTBEAT_TIMEOUT_SECONDS
from db import Batch, Client, Task, World, get_db_session, init_db
from sqlalchemy import delete, select


@pytest.fixture(autouse=True)
async def clean_db():
    await init_db()
    async with get_db_session() as session:
        await session.execute(delete(Batch))
        await session.execute(delete(Task))
        await session.execute(delete(World))
        await session.execute(delete(Client))
        await session.commit()
    yield
    async with get_db_session() as session:
        await session.execute(delete(Batch))
        await session.execute(delete(Task))
        await session.execute(delete(World))
        await session.execute(delete(Client))
        await session.commit()


async def test_sweep_dead_clients_reassigns_in_one_pass():
    from api import _sweep_dead_clients_once

    old = datetime.datetime.fromtimestamp(
        datetime.datetime.now(datetime.timezone.utc).timestamp() - HEARTBEAT_TIMEOUT_SECONDS - 30,
        tz=datetime.timezone.utc,
    )
    async with get_db_session() as session:
        world = World(name="sweep-world", seed=1)
        client = Client(token="dead", last_seen=old)
        session.add_all([world, client])
        await session.flush()
        batch = Batch(
            world_id=world.id,
            region_x=0,
            region_z=0,
            status="working",
            assigned_to=client.id,
            assignment_slot=0,
        )
        session.add(batch)
        await session.commit()
        batch_id = batch.id

    assert await _sweep_dead_clients_once() == 1

    async with get_db_session() as session:
        batch = (await session.execute(select(Batch).where(Batch.id == batch_id))).scalar_one()
        assert batch.status == "pending"
        assert batch.assigned_to is None


async def test_update_state_counts_by_status():
    from api import _update_state_once
    from state import server_state

    async with get_db_session() as session:
        world = World(name="count-world", seed=1)
        client = Client(token="alive", last_seen=datetime.datetime.now(datetime.timezone.utc))
        session.add_all([world, client])
        await session.flush()
        for index, status in enumerate(("pending", "assigned", "working", "completed", "validated")):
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

    await _update_state_once()

    snapshot = server_state.snapshot()
    assert snapshot.pending_tasks == 1
    assert snapshot.assigned_tasks == 1
    assert snapshot.working_tasks == 1
    assert snapshot.completed_tasks == 1
    assert snapshot.validated_tasks == 1
    assert snapshot.active_clients == 1
