"""Tests for world metadata upload and complete export."""

import datetime
import io
import tarfile

import jwt
import pytest
from db import Client, get_db_session, init_db
from fastapi.testclient import TestClient
from sqlalchemy import delete

_SECRET = "test-secret-key-with-at-least-32-bytes"


class FakeConfig:
    world_name = "meta-world"


@pytest.fixture(autouse=True)
async def clean_db():
    await init_db()
    async with get_db_session() as session:
        await session.execute(delete(Client))
        await session.commit()
    yield


@pytest.fixture(autouse=True)
def auth_secret(monkeypatch):
    from routes import auth

    monkeypatch.setattr(auth, "_secret_key_cache", _SECRET)


@pytest.fixture
def api_client(monkeypatch, tmp_path):
    from routes import tasks

    monkeypatch.setattr(tasks, "Config", lambda: FakeConfig())
    monkeypatch.setattr(tasks, "WORLD_META_DIR", tmp_path / "meta")

    from api import app

    return TestClient(app)


def _token() -> str:
    return jwt.encode(
        {
            "client_id": 1,
            "exp": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1),
        },
        _SECRET,
        algorithm="HS256",
    )


def _archive(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def test_metadata_upload_extracts_world_files(api_client, tmp_path):
    body = _archive({"level.dat": b"level", "data/idcounts.dat": b"data"})

    resp = api_client.put(
        "/tasks/world/metadata",
        content=body,
        headers={"Authorization": f"Bearer {_token()}", "Content-Type": "application/gzip"},
    )

    assert resp.status_code == 200
    assert (tmp_path / "meta" / "meta-world" / "level.dat").read_bytes() == b"level"
    assert (tmp_path / "meta" / "meta-world" / "data" / "idcounts.dat").read_bytes() == b"data"


def test_metadata_upload_rejects_region_files(api_client):
    body = _archive({"region/r.0.0.mca": b"region"})

    resp = api_client.put(
        "/tasks/world/metadata",
        content=body,
        headers={"Authorization": f"Bearer {_token()}", "Content-Type": "application/gzip"},
    )

    assert resp.status_code == 400
