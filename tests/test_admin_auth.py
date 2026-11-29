"""Tests for the admin-token dependency."""

import pytest
from fastapi import HTTPException
from routes.auth import require_admin


async def test_requires_configuration(monkeypatch):
    monkeypatch.delenv("CHUNKDMESH_ADMIN_TOKEN", raising=False)
    with pytest.raises(HTTPException) as exc:
        await require_admin(None)
    assert exc.value.status_code == 503


async def test_rejects_missing_token(monkeypatch):
    monkeypatch.setenv("CHUNKDMESH_ADMIN_TOKEN", "secret")
    with pytest.raises(HTTPException) as exc:
        await require_admin(None)
    assert exc.value.status_code == 401


async def test_rejects_wrong_token(monkeypatch):
    monkeypatch.setenv("CHUNKDMESH_ADMIN_TOKEN", "secret")
    with pytest.raises(HTTPException) as exc:
        await require_admin("Bearer wrong")
    assert exc.value.status_code == 403


async def test_accepts_admin_token(monkeypatch):
    monkeypatch.setenv("CHUNKDMESH_ADMIN_TOKEN", "secret")
    assert await require_admin("Bearer secret") == {"role": "admin"}
