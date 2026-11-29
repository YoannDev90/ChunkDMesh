"""Task generation and client assignment."""

from __future__ import annotations

import asyncio
import logging
import math
import random

from config import Config
from db import Batch, Client, Task, World, get_db_session
from geometry import generate_spiral_order, region_intersects_shape
from sqlalchemy import func, insert, literal, select
from sqlalchemy.exc import IntegrityError

logger = logging.getLogger(__name__)

MAX_ASSIGNMENTS = 2
MAX_ACTIVE_BATCHES_PER_CLIENT = 3
DEFAULT_ACTIVE_BATCHES_PER_CLIENT = 1
POWER_SCORE_BATCH_THRESHOLD = 8.0
BENCHMARK_SCORE_BATCH_THRESHOLD = 5.0
CLAIM_ATTEMPTS = 20
REGION_SIZE_BLOCKS = 512


def active_batch_limit(power_score: float | None, benchmark_score: float | None) -> int:
    """Return how many active batches a client may hold.

    Benchmark throughput is preferred when available; power score is the
    fallback for clients that have not run the generation benchmark.
    """
    benchmark = benchmark_score or 0.0
    power = power_score or 0.0
    if benchmark >= BENCHMARK_SCORE_BATCH_THRESHOLD * 4:
        return MAX_ACTIVE_BATCHES_PER_CLIENT
    if benchmark >= BENCHMARK_SCORE_BATCH_THRESHOLD:
        return 2
    if power >= POWER_SCORE_BATCH_THRESHOLD * 4:
        return MAX_ACTIVE_BATCHES_PER_CLIENT
    if power >= POWER_SCORE_BATCH_THRESHOLD:
        return 2
    return DEFAULT_ACTIVE_BATCHES_PER_CLIENT


def _center_region(config) -> tuple[int, int]:
    """Return the region containing the configured center block, if any."""
    center = getattr(config, "center", None)
    if not center or center[0] is None or center[1] is None:
        return 0, 0
    return math.floor(float(center[0]) / REGION_SIZE_BLOCKS), math.floor(float(center[1]) / REGION_SIZE_BLOCKS)


async def fill_tasks_table(config: Config):
    """Fills the tasks table with regions in spiral order from center."""
    async with get_db_session() as session:
        world = await _get_or_create_world(session, config)
        existing = await session.execute(select(func.count(Task.id)).where(Task.world_id == world.id))
        if existing.scalar() > 0:
            logger.info("Tasks table already populated for %s, skipping fill.", world.name)
            return

        radius_chunks = config.radius
        shape = config.shape
        radius_regions = math.ceil(radius_chunks / 32)

        logger.info(
            "Filling tasks table with shape %s and radius %d chunks (%d regions)...",
            shape,
            radius_chunks,
            radius_regions,
        )

        center_rx, center_rz = _center_region(config)
        tasks_to_add = []
        for rx, rz in generate_spiral_order(radius_regions):
            if region_intersects_shape(rx, rz, shape, radius_chunks):
                tasks_to_add.append(Task(world_id=world.id, region_x=rx + center_rx, region_z=rz + center_rz))

            if len(tasks_to_add) >= 1000:
                session.add_all(tasks_to_add)
                await session.commit()
                tasks_to_add = []

        if tasks_to_add:
            session.add_all(tasks_to_add)
            await session.commit()

    logger.info("Tasks table filled in spiral order from center.")


async def _get_or_create_world(session, config) -> World:
    """Return the configured world row, creating it once under a unique name."""
    world_result = await session.execute(select(World).where(World.name == config.world_name).limit(1))
    world = world_result.scalar_one_or_none()
    if world:
        return world

    world = World(
        name=config.world_name,
        seed=int(config.seed),
        mc_version=config.minecraft_version,
        loader_type=config.minecraft_loader,
        status="active",
    )
    session.add(world)
    await session.flush()
    return world


async def _claim_task(client_id: int, config, max_assign: int):
    """Atomically insert one batch for the nearest available region."""
    async with get_db_session() as session:
        world = await _get_or_create_world(session, config)
        client_result = await session.execute(select(Client).where(Client.id == client_id).limit(1))
        client = client_result.scalar_one_or_none()
        if client is None:
            raise ValueError("Client not found")
        active_limit = active_batch_limit(client.power_score, client.benchmark_score)

        count_subq = (
            select(func.count(Batch.id))
            .where(
                Batch.world_id == world.id,
                Batch.region_x == Task.region_x,
                Batch.region_z == Task.region_z,
                Batch.status.in_(["assigned", "working", "completed", "validated"]),
            )
            .correlate(Task)
            .scalar_subquery()
        )

        client_active_subq = (
            select(func.count(Batch.id))
            .where(
                Batch.assigned_to == client_id,
                Batch.status.in_(["assigned", "working"]),
            )
            .scalar_subquery()
        )
        failed_subq = (
            select(func.count(Batch.id))
            .where(
                Batch.world_id == world.id,
                Batch.region_x == Task.region_x,
                Batch.region_z == Task.region_z,
                Batch.status == "failed",
            )
            .correlate(Task)
            .scalar_subquery()
        )
        retry_count_subq = (
            select(func.coalesce(func.max(Batch.retry_count), 0))
            .where(
                Batch.world_id == world.id,
                Batch.region_x == Task.region_x,
                Batch.region_z == Task.region_z,
            )
            .correlate(Task)
            .scalar_subquery()
        )

        candidate = (
            select(
                literal(client_id).label("assigned_to"),
                literal(world.id).label("world_id"),
                Task.region_x.label("region_x"),
                Task.region_z.label("region_z"),
                count_subq.label("assignment_slot"),
                literal("assigned").label("status"),
                retry_count_subq.label("retry_count"),
            )
            .where(
                Task.world_id == world.id,
                count_subq < max_assign,
                client_active_subq < active_limit,
                failed_subq == 0,
            )
            .order_by(Task.id)
            .limit(1)
        )
        result = await session.execute(
            insert(Batch)
            .from_select(
                ["assigned_to", "world_id", "region_x", "region_z", "assignment_slot", "status", "retry_count"],
                candidate,
            )
            .returning(Batch.id, Batch.region_x, Batch.region_z)
        )
        row = result.one_or_none()
        if row is None:
            raise ValueError("No available tasks")
        await session.commit()

    return row.id, [(row.region_x, row.region_z)]


async def attribute_tasks_to_client(client_id: int):
    """Assign next available task to client in spiral order from center."""
    config = Config()
    await config.validate()
    max_assign = MAX_ASSIGNMENTS if config.verification else 1

    for attempt in range(1, CLAIM_ATTEMPTS + 1):
        try:
            batch_id, region_coords = await _claim_task(client_id, config, max_assign)
        except IntegrityError as exc:
            if "UNIQUE constraint failed" not in str(exc.orig):
                raise
            logger.info(
                "Task claim raced for client %s, retrying (%d/%d)",
                client_id,
                attempt,
                CLAIM_ATTEMPTS,
            )
            await asyncio.sleep(random.uniform(0.005, 0.02) * attempt)
            continue

        logger.info("Attributed %s to client %s (attempt %d)", region_coords, client_id, attempt)
        return batch_id, region_coords

    raise ValueError("No available tasks")
