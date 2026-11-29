"""FastAPI entrypoint for ChunkDMesh orchestrator.

Thin shell: lifespan, middleware, router includes, run_api().
"""

import asyncio
import logging
import os
import time as _time
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from constants import HEARTBEAT_TIMEOUT_SECONDS, MAX_TASK_RETRIES
from db import Batch, Client, get_db_session
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from routes import admin, assets, auth, client, map, tasks, tiles
from sqlalchemy import case, func, select, text, update
from state import server_state
from storage_manager import REGIONS_DIR, ChunkStorage

logger = logging.getLogger(__name__)

_SRV = Path(__file__).resolve().parent
_ROOT = _SRV.parent


async def _sweep_dead_clients_once() -> int:
    """Reassign batches from dead clients in one UPDATE; return row count."""
    from datetime import datetime as _dt
    from datetime import timezone as _tz

    cutoff = _time.time() - HEARTBEAT_TIMEOUT_SECONDS
    cutoff_dt = _dt.fromtimestamp(cutoff, tz=_tz.utc)
    dead_clients = select(Client.id).where(
        Client.last_seen.isnot(None),
        Client.last_seen < cutoff_dt,
    )

    async with get_db_session() as session:
        result = await session.execute(
            update(Batch)
            .where(
                Batch.assigned_to.in_(dead_clients),
                Batch.status.in_(["assigned", "working"]),
            )
            .values(
                status=case(
                    (Batch.retry_count + 1 >= MAX_TASK_RETRIES, "failed"),
                    else_="pending",
                ),
                assigned_to=None,
                retry_count=Batch.retry_count + 1,
            )
        )
        reassigned = max(0, result.rowcount or 0)
        if reassigned:
            await session.commit()

    if reassigned:
        server_state.log("♻", f"Reassigned {reassigned} batch(es) from dead clients")
        logger.warning("Reassigned %d batches from dead clients", reassigned)
    return reassigned


async def _sweep_dead_clients():
    """Periodically detect and reassign batches from dead clients."""
    while True:
        try:
            await asyncio.sleep(30)
            await _sweep_dead_clients_once()
        except Exception:
            logger.exception("Dead client sweeper error")


async def _update_state_once() -> None:
    """Poll task and client counts once and publish them to server_state."""
    async with get_db_session() as session:
        rows = (await session.execute(select(Batch.status, func.count(Batch.id)).group_by(Batch.status))).all()
        counts = {status: count for status, count in rows}
        client_count = (await session.execute(select(func.count(Client.id)))).scalar() or 0

    server_state.update_task_counts(
        pending=counts.get("pending", 0),
        assigned=counts.get("assigned", 0),
        working=counts.get("working", 0),
        completed=counts.get("completed", 0),
        validated=counts.get("validated", 0),
    )
    server_state.update_clients(client_count)


async def _update_state_loop():
    """Periodically poll DB and push counts into server_state for TUI."""
    while True:
        try:
            await asyncio.sleep(3)
            await _update_state_once()
        except Exception:
            logger.exception("State update loop error")


@asynccontextmanager
async def lifespan(app_instance):
    """Application lifespan: load config, start background tasks, cleanup on shutdown."""
    # Load world config for TUI display
    from config import Config

    try:
        cfg = Config()
        await cfg.validate()
        server_state.set_world_config(
            {
                "world_name": cfg.world_name,
                "minecraft_version": cfg.minecraft_version,
                "minecraft_loader": cfg.minecraft_loader,
                "seed": cfg.seed,
                "shape": cfg.shape,
                "dimension": cfg.dimension,
                "radius": cfg.radius,
            }
        )
    except Exception:
        logger.exception("Failed to load world config for TUI")

    sweep_task = asyncio.create_task(_sweep_dead_clients())
    state_task = asyncio.create_task(_update_state_loop())
    server_state.log("★", "Server started")
    yield
    sweep_task.cancel()
    state_task.cancel()


app = FastAPI(
    title="ChunkDMesh Orchestrator",
    version="0.1.0",
    lifespan=lifespan,
)

FAVICON_PATH = _SRV / "config" / "favicon.ico"


@app.middleware("http")
async def access_log_middleware(request: Request, call_next):
    """Log every request path and status code to server_state."""
    resp = await call_next(request)
    server_state.record_request(request.url.path, resp.status_code)
    return resp


app.include_router(auth.router)
app.include_router(client.router)
app.include_router(tasks.router)
app.include_router(assets.router)
app.include_router(admin.router)
app.include_router(map.router)
app.include_router(tiles.router)


@app.get("/")
async def root(request: Request):
    """Root endpoint returning project info."""
    return JSONResponse({"project": "ChunkDMesh", "message": "Welcome to ChunkDMesh API"})


@app.get("/health")
async def health(request: Request):
    """Check database and region storage availability."""
    database = "ok"
    try:
        async with get_db_session() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Health check database failure")
        database = "error"

    storage = "ok"
    try:
        REGIONS_DIR.mkdir(parents=True, exist_ok=True)
        probe = REGIONS_DIR / ".health"
        probe.touch()
        probe.unlink(missing_ok=True)
    except OSError:
        logger.exception("Health check storage failure")
        storage = "error"

    healthy = database == "ok" and storage == "ok"
    return JSONResponse(
        {
            "status": "ok" if healthy else "degraded",
            "database": database,
            "storage": storage,
            "paused": server_state.snapshot().paused,
        },
        status_code=200 if healthy else 503,
    )


@app.get("/metrics", response_class=PlainTextResponse)
async def metrics(request: Request):
    """Expose minimal Prometheus-style metrics without extra dependencies."""
    async with get_db_session() as session:
        rows = (await session.execute(select(Batch.status, func.count(Batch.id)).group_by(Batch.status))).all()
        clients = (await session.execute(select(func.count(Client.id)))).scalar() or 0

    stats = server_state.snapshot()
    lines = [
        "# HELP chunkdmesh_up Whether the orchestrator is running.",
        "# TYPE chunkdmesh_up gauge",
        "chunkdmesh_up 1",
        "# HELP chunkdmesh_paused Whether new batch assignments are paused.",
        "# TYPE chunkdmesh_paused gauge",
        f"chunkdmesh_paused {int(stats.paused)}",
        "# HELP chunkdmesh_clients Registered clients.",
        "# TYPE chunkdmesh_clients gauge",
        f"chunkdmesh_clients {clients}",
        "# HELP chunkdmesh_batches Batch count by status.",
        "# TYPE chunkdmesh_batches gauge",
    ]
    counts = {status: count for status, count in rows}
    for status in ("pending", "assigned", "working", "completed", "validated", "hash_error", "failed"):
        lines.append(f'chunkdmesh_batches{{status="{status}"}} {counts.get(status, 0)}')
    lines.extend(
        [
            "# HELP chunkdmesh_storage_mb Region storage size in MB.",
            "# TYPE chunkdmesh_storage_mb gauge",
            f"chunkdmesh_storage_mb {ChunkStorage().total_size_mb()}",
            "# HELP chunkdmesh_uptime_seconds Server uptime in seconds.",
            "# TYPE chunkdmesh_uptime_seconds counter",
            f"chunkdmesh_uptime_seconds {_time.time() - stats.start_time:.1f}",
        ]
    )
    return PlainTextResponse("\n".join(lines) + "\n")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    """Serve favicon.ico."""
    return FileResponse(FAVICON_PATH, media_type="image/x-icon")


async def run_api():
    """Start uvicorn server with configured host/port and unified logging."""
    root_logger = logging.getLogger()
    host = os.environ.get("CHUNKMESH_HOST", "0.0.0.0")
    port = int(os.environ.get("CHUNKMESH_PORT", "8000"))

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="info",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        _uvlog = logging.getLogger(name)
        _uvlog.handlers = root_logger.handlers[:]
        _uvlog.setLevel(root_logger.level)
        _uvlog.propagate = False

    await server.serve()


if __name__ == "__main__":
    uvicorn.run(app)
