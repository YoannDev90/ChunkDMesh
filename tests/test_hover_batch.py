"""Tests for batched hover uploads."""

import datetime
import json

import jwt
import pytest
import zstd
from fastapi.testclient import TestClient

_SECRET = "test-secret-key-with-at-least-32-bytes"


@pytest.fixture
def client(monkeypatch, tmp_path):
    from routes import auth, tiles

    monkeypatch.setattr(auth, "_secret_key_cache", _SECRET)
    monkeypatch.setattr(tiles, "_DATA", tmp_path)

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


def test_batch_hover_writes_files(client, tmp_path):
    items = [
        {"chunk_x": 1, "chunk_z": 2, "terrain": {"block": "stone"}},
        {"chunk_x": 3, "chunk_z": 4, "terrain": {"block": "grass"}},
        {"chunk_x": "bad", "chunk_z": 5, "terrain": {}},
    ]
    body = zstd.compress(json.dumps(items).encode())

    resp = client.put(
        "/tiles/hover/batch",
        content=body,
        headers={"Authorization": f"Bearer {_token()}", "Content-Type": "application/octet-stream"},
    )

    assert resp.status_code == 200
    assert resp.json()["count"] == 2
    cache = tmp_path / ".map_cache"
    assert json.loads((cache / "hover_1_2.json").read_text()) == {"block": "stone"}
    assert json.loads((cache / "hover_3_4.json").read_text()) == {"block": "grass"}
    assert not (cache / "hover_bad_5.json").exists()


def test_batch_hover_rejects_non_list(client):
    body = zstd.compress(b'{"chunk_x": 1}')
    resp = client.put(
        "/tiles/hover/batch",
        content=body,
        headers={"Authorization": f"Bearer {_token()}"},
    )
    assert resp.status_code == 400
