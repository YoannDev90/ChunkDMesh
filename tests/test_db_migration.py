"""Tests for legacy task-table migration."""

import asyncio
import tempfile
from pathlib import Path

from db import _migrate_tasks_world_id
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


def _run_migration(legacy_sql: str):
    path = Path(tempfile.mktemp(suffix=".db"))
    try:

        async def migrate():
            engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
            try:
                async with engine.begin() as conn:
                    await conn.exec_driver_sql("CREATE TABLE worlds (id INTEGER PRIMARY KEY, name TEXT)")
                    await conn.exec_driver_sql("INSERT INTO worlds (id, name) VALUES (1, 'w')")
                    await conn.exec_driver_sql(legacy_sql)
                    await conn.exec_driver_sql("INSERT INTO tasks (region_x, region_z) VALUES (0, 0)")
                    await _migrate_tasks_world_id(conn)
                    return (await conn.execute(text("SELECT world_id, region_x, region_z FROM tasks"))).all()
            finally:
                await engine.dispose()

        return asyncio.run(migrate())
    finally:
        path.unlink(missing_ok=True)


def test_legacy_global_tasks_are_backfilled():
    rows = _run_migration(
        "CREATE TABLE tasks (id INTEGER PRIMARY KEY, region_x INTEGER NOT NULL, "
        "region_z INTEGER NOT NULL, CONSTRAINT uq_task_region UNIQUE (region_x, region_z))"
    )
    assert rows == [(1, 0, 0)]


def test_legacy_world_scoped_tasks_keep_their_world():
    rows = _run_migration(
        "CREATE TABLE tasks (id INTEGER PRIMARY KEY, world_id INTEGER, region_x INTEGER NOT NULL, "
        "region_z INTEGER NOT NULL, CONSTRAINT uq_task_region UNIQUE (region_x, region_z))"
    )
    assert rows == [(1, 0, 0)]
