"""Tests for the FastAPI endpoints."""

import datetime

import jwt
import pytest

pytest.importorskip("fastapi.testclient")

from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def client():
    from api import app

    return TestClient(app)


def _client_token(monkeypatch) -> str:
    from routes import auth

    monkeypatch.setattr(auth, "_secret_key_cache", "test-secret-key-with-at-least-32-bytes")
    return jwt.encode(
        {
            "client_id": 1,
            "exp": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1),
        },
        "test-secret-key-with-at-least-32-bytes",
        algorithm="HS256",
    )


class TestHealthEndpoint:
    def test_health(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"


class TestRootEndpoint:
    def test_root(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        assert resp.json()["project"] == "ChunkDMesh"


class TestClientVersion:
    def test_version_is_reported(self, client):
        resp = client.get("/client/version")
        assert resp.status_code == 200
        assert resp.json()["version"]


class TestPathTraversal:
    def test_download_rejects_traversal(self, client, monkeypatch):
        monkeypatch.setenv("CHUNKDMESH_ADMIN_TOKEN", "test-admin")
        resp = client.get(
            "/admin/download/%2e%2e/%2e%2e/etc/passwd",
            headers={"Authorization": "Bearer test-admin"},
        )
        assert resp.status_code in (400, 404)

    def test_upload_rejects_traversal(self, client, monkeypatch):
        token = _client_token(monkeypatch)
        resp = client.put(
            "/tasks/upload/999",
            content=b"fake",
            headers={
                "Authorization": f"Bearer {token}",
                "X-Filename": "../../evil.mca",
                "Content-Type": "application/octet-stream",
            },
        )
        assert resp.status_code == 400
