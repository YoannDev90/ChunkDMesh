"""Tests for per-connection SQLite configuration."""

from db import get_db_session, init_db
from sqlalchemy import text


async def test_sqlite_pragmas_apply_to_connections():
    await init_db()

    async with get_db_session() as session:
        foreign_keys = (await session.execute(text("PRAGMA foreign_keys"))).scalar()
        cache_size = (await session.execute(text("PRAGMA cache_size"))).scalar()
        synchronous = (await session.execute(text("PRAGMA synchronous"))).scalar()
        temp_store = (await session.execute(text("PRAGMA temp_store"))).scalar()

    assert foreign_keys == 1
    assert cache_size == -32000
    assert synchronous == 1  # NORMAL
    assert temp_store == 2  # MEMORY
