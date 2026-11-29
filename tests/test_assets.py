"""Tests for asset routes, including P2P torrent metadata."""

import datetime

import jwt
import pytest
from fastapi.testclient import TestClient

_SECRET = "test-secret-key-with-at-least-32-bytes"


@pytest.fixture
def api_client(monkeypatch):
    from routes import assets, auth

    monkeypatch.setattr(auth, "_secret_key_cache", _SECRET)
    monkeypatch.setattr(auth, "_login_attempts", {})
    from api import app

    return TestClient(app), assets


def _headers() -> dict:
    token = jwt.encode(
        {
            "client_id": 1,
            "exp": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1),
        },
        _SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def test_mods_torrent_requires_mods_zip(api_client, tmp_path, monkeypatch):
    client, assets = api_client
    monkeypatch.setattr(assets, "_DATA", tmp_path)
    assert client.get("/assets/mods.torrent", headers=_headers()).status_code == 404


def test_mods_torrent_is_created(api_client, tmp_path, monkeypatch):
    client, assets = api_client
    import p2p_server

    monkeypatch.setattr(assets, "_DATA", tmp_path)
    monkeypatch.setattr(p2p_server, "TORRENTS_DIR", tmp_path / "torrents")
    (tmp_path / "mods.zip").write_bytes(b"mods" * 100)

    resp = client.get("/assets/mods.torrent", headers=_headers())

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/x-bittorrent"
    assert resp.content.startswith(b"d8:announce")
    assert "mods.torrent" in resp.headers["content-disposition"]
