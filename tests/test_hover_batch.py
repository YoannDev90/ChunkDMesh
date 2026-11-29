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
    from routes import map as map_routes

    monkeypatch.setattr(auth, "_secret_key_cache", _SECRET)
    monkeypatch.setattr(tiles, "_DATA", tmp_path)
    monkeypatch.setattr(map_routes, "_DATA", tmp_path)
    monkeypatch.setattr(map_routes, "_map_generator", None)

    from api import app

    yield TestClient(app)
    map_routes._map_generator = None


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

    from routes import map as map_routes

    memory_cache = map_routes._init_map_generator()["cache"]
    assert memory_cache.get_hover_data(1, 2) == {"block": "stone"}


def test_batch_tile_updates_memory_cache(client, tmp_path):
    import struct

    png = b"\x89PNG\r\n\x1a\nnot-a-real-png"
    payload = struct.pack("<iiI", 5, 6, len(png)) + png

    resp = client.put(
        "/tiles/upload/batch",
        content=zstd.compress(payload),
        headers={"Authorization": f"Bearer {_token()}"},
    )

    assert resp.status_code == 200
    assert (tmp_path / ".map_cache" / "z5_x5_z6.png").read_bytes() == png

    from routes import map as map_routes

    memory_cache = map_routes._init_map_generator()["cache"]
    assert memory_cache.get_tile_png(5, 6) == png


def test_batch_hover_rejects_non_list(client):
    body = zstd.compress(b'{"chunk_x": 1}')
    resp = client.put(
        "/tiles/hover/batch",
        content=body,
        headers={"Authorization": f"Bearer {_token()}"},
    )
    assert resp.status_code == 400
