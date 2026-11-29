"""Asynchronous SQLAlchemy models and DB initialization helpers.

Defines the main tables used by the orchestrator and provides an
`init_db()` coroutine that will create the tables for the configured
database. By default this uses SQLite (aiosqlite) and the local
`data/chunkdmesh.db` file.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime
from pathlib import Path

from sqlalchemy import BIGINT, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, event, func, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

logger = logging.getLogger(__name__)

_DB_DIR = Path(__file__).resolve().parent.parent / "data"
_DB_DIR.mkdir(parents=True, exist_ok=True)
DATABASE_URL = f"sqlite+aiosqlite:///{_DB_DIR / 'chunkdmesh.db'}"


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for all ORM models."""

    pass


class Client(Base):
    """Minecraft client that renders chunks for the orchestrator."""

    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str | None] = mapped_column(String(128), unique=True)
    ip: Mapped[str | None] = mapped_column(String(45))
    power_score: Mapped[float | None] = mapped_column()
    benchmark_score: Mapped[float | None] = mapped_column()
    last_seen: Mapped[datetime | None] = mapped_column(DateTime)

    batches: Mapped[list[Batch]] = relationship("Batch", back_populates="client")


class World(Base):
    """Minecraft world configuration stored in the database."""

    __tablename__ = "worlds"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    seed: Mapped[int] = mapped_column(BIGINT, nullable=False)
    mc_version: Mapped[str | None] = mapped_column(String(50))
    loader_type: Mapped[str | None] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(50), default="pending")

    __table_args__ = (UniqueConstraint("name", name="uq_worlds_name"),)

    batches: Mapped[list[Batch]] = relationship("Batch", back_populates="world")


class Batch(Base):
    """Region batch assigned to a client for rendering."""

    __tablename__ = "batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    world_id: Mapped[int] = mapped_column(ForeignKey("worlds.id"), nullable=False)
    region_x: Mapped[int] = mapped_column(Integer, nullable=False)
    region_z: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(50), default="pending")
    assigned_to: Mapped[int | None] = mapped_column(ForeignKey("clients.id"))
    assignment_slot: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index(
            "uq_batches_region_slot_active",
            "world_id",
            "region_x",
            "region_z",
            "assignment_slot",
            unique=True,
            sqlite_where=text("status IN ('assigned', 'working', 'completed', 'validated')"),
        ),
    )

    world: Mapped[World] = relationship("World", back_populates="batches")
    client: Mapped[Client | None] = relationship("Client", back_populates="batches")
    validations: Mapped[list[Validation]] = relationship("Validation", back_populates="batch")


class Task(Base):
    """Available region rendering task for one world."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    world_id: Mapped[int] = mapped_column(ForeignKey("worlds.id"), nullable=False)
    region_x: Mapped[int] = mapped_column(Integer, nullable=False)
    region_z: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (UniqueConstraint("world_id", "region_x", "region_z", name="uq_task_world_region"),)


class Validation(Base):
    """Validation record for a rendered region file hash."""

    __tablename__ = "validations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id"), nullable=False)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), nullable=False)
    file_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    storage_path: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    batch: Mapped[Batch] = relationship("Batch", back_populates="validations")


# Async engine & session factory
engine = create_async_engine(DATABASE_URL, echo=False, future=True, connect_args={"timeout": 30})
AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@event.listens_for(engine.sync_engine, "connect")
def _configure_sqlite_connection(dbapi_connection, _connection_record):
    """Apply per-connection SQLite settings to every pooled connection."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA cache_size=-32000")  # 32 MB per connection
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA mmap_size=268435456")
        cursor.execute("PRAGMA temp_store=MEMORY")
        cursor.execute("PRAGMA wal_autocheckpoint=1000")
        cursor.execute("PRAGMA journal_size_limit=67108864")
    finally:
        cursor.close()


async def _migrate_tasks_world_id(conn) -> None:
    """Rebuild the legacy global task table with a world_id column."""
    result = await conn.exec_driver_sql("SELECT sql FROM sqlite_master WHERE type='table' AND name='tasks'")
    row = result.fetchone()
    if not row or ("world_id" in row[0] and "uq_task_region" not in row[0]):
        return

    await conn.exec_driver_sql("ALTER TABLE tasks RENAME TO tasks_legacy")
    await conn.exec_driver_sql(
        """
        CREATE TABLE tasks (
            id INTEGER NOT NULL,
            world_id INTEGER NOT NULL,
            region_x INTEGER NOT NULL,
            region_z INTEGER NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT uq_task_world_region UNIQUE (world_id, region_x, region_z),
            FOREIGN KEY(world_id) REFERENCES worlds (id)
        )
        """
    )
    legacy_columns = {row[1] for row in (await conn.exec_driver_sql("PRAGMA table_info(tasks_legacy)")).fetchall()}
    world_expr = (
        "COALESCE(world_id, (SELECT id FROM worlds ORDER BY id LIMIT 1))"
        if "world_id" in legacy_columns
        else "(SELECT id FROM worlds ORDER BY id LIMIT 1)"
    )
    await conn.exec_driver_sql(
        f"""
        INSERT INTO tasks (id, world_id, region_x, region_z)
        SELECT id, {world_expr}, region_x, region_z
        FROM tasks_legacy
        WHERE {world_expr} IS NOT NULL
        """
    )
    await conn.exec_driver_sql("DROP TABLE tasks_legacy")
    logger.info("Migrated tasks table to world-scoped regions")


async def init_db() -> None:
    """Create database tables with WAL mode + indexes."""
    async with engine.begin() as conn:
        # WAL is persistent; per-connection pragmas are applied on connect.
        await conn.exec_driver_sql("PRAGMA journal_mode=WAL")

        await conn.run_sync(Base.metadata.create_all)
        await _migrate_tasks_world_id(conn)

        # Lightweight migration for databases created before assignment_slot.
        with contextlib.suppress(OperationalError):
            await conn.exec_driver_sql("ALTER TABLE batches ADD COLUMN assignment_slot INTEGER NOT NULL DEFAULT 0")

        # Indexes for frequent queries
        await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS idx_batches_region ON batches(region_x, region_z)")
        await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS idx_batches_status ON batches(status)")
        await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS idx_batches_assigned ON batches(assigned_to)")
        await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS idx_batches_world_status ON batches(world_id, status)")
        await conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS idx_batches_assigned_status ON batches(assigned_to, status)"
        )
        await conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS idx_batches_world_region_status "
            "ON batches(world_id, region_x, region_z, status)"
        )
        await conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS idx_validations_batch_path ON validations(batch_id, storage_path)"
        )
        await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS idx_clients_token ON clients(token)")
        await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS idx_tasks_world ON tasks(world_id)")

        # One active batch per (world, region, verification slot). Pending and
        # hash_error rows are excluded so a region can be retried.
        try:
            await conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_batches_region_slot_active "
                "ON batches(world_id, region_x, region_z, assignment_slot) "
                "WHERE status IN ('assigned', 'working', 'completed', 'validated')"
            )
        except OperationalError:
            logger.exception("Could not create unique batch index; clean duplicate active batches")

        try:
            await conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_worlds_name ON worlds(name)")
        except OperationalError:
            logger.exception("Could not create unique world-name index; clean duplicate world names")

        await conn.exec_driver_sql("PRAGMA optimize")


def get_db_session() -> AsyncSession:
    """Get a new async database session."""
    return AsyncSessionLocal()


if __name__ == "__main__":
    asyncio.run(init_db())
