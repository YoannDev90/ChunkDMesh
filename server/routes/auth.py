"""Auth routes: login, token verification, secret key management."""

from __future__ import annotations

import datetime
import logging
import os
import secrets
import threading
import time
from pathlib import Path

from config import Config
from constants import HEARTBEAT_TIMEOUT_SECONDS, JWT_EXPIRY_HOURS, LOGIN_RATE_LIMIT_PER_MINUTE
from db import Client, get_db_session
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from jwt import ExpiredSignatureError, PyJWTError, decode, encode
from pydantic import BaseModel
from sqlalchemy import func, select

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

_SRV = Path(__file__).resolve().parent.parent

_secret_key_cache: str | None = None
_secret_key_lock = threading.Lock()

_login_attempts: dict[str, list[float]] = {}
_login_attempts_lock = threading.Lock()


def _check_login_rate_limit(client_host: str) -> None:
    """Reject repeated logins from the same address within one minute."""
    now = time.monotonic()
    with _login_attempts_lock:
        attempts = [stamp for stamp in _login_attempts.get(client_host, []) if now - stamp < 60]
        if len(attempts) >= LOGIN_RATE_LIMIT_PER_MINUTE:
            raise HTTPException(status_code=429, detail="Too many login attempts; retry shortly")
        attempts.append(now)
        _login_attempts[client_host] = attempts
        if len(_login_attempts) > 1000:
            for host in [host for host, stamps in _login_attempts.items() if not stamps or now - stamps[-1] >= 60]:
                _login_attempts.pop(host, None)


def get_secret_key() -> str:
    """Load or generate JWT secret key from config/key.pem."""
    global _secret_key_cache
    if _secret_key_cache is not None:
        return _secret_key_cache

    with _secret_key_lock:
        if _secret_key_cache is not None:
            return _secret_key_cache
        key_path = _SRV / "config" / "key.pem"
        if key_path.exists():
            _secret_key_cache = key_path.read_text().strip()
            return _secret_key_cache

        key = secrets.token_hex(64)
        key_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, key.encode())
        finally:
            os.close(fd)
        _secret_key_cache = key
        return key


async def verify_token(authorization: str | None = Header(None)):
    """Verify JWT token from Authorization header. Returns decoded payload."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid token")

    token = authorization.split(" ")[1]
    sk_key = get_secret_key()
    try:
        payload = decode(token, sk_key, algorithms=["HS256"], options={"require": ["exp"]})
        return payload
    except ExpiredSignatureError as err:
        raise HTTPException(status_code=401, detail="Token expired") from err
    except PyJWTError as err:
        raise HTTPException(status_code=401, detail="Invalid token") from err


class LoginRequest(BaseModel):
    """Client login payload with power score and optional invite token."""

    power_score: float
    invite_token: str | None = None


def get_invite_token() -> str | None:
    """Return the configured invite token, if any."""
    return os.environ.get("CHUNKDMESH_INVITE_TOKEN") or None


def get_admin_token() -> str | None:
    """Return the configured admin token, if any."""
    return os.environ.get("CHUNKDMESH_ADMIN_TOKEN") or None


async def require_admin(authorization: str | None = Header(None)):
    """Require the operator's admin token for mutating/export admin routes.

    Client JWTs are intentionally not accepted here: every anonymous caller can
    obtain one from /auth/login.
    """
    admin_token = get_admin_token()
    if not admin_token:
        raise HTTPException(
            status_code=503,
            detail="Admin token is not configured; set CHUNKDMESH_ADMIN_TOKEN",
        )
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing admin token")

    supplied = authorization.split(" ", 1)[1]
    if not secrets.compare_digest(supplied, admin_token):
        raise HTTPException(status_code=403, detail="Invalid admin token")
    return {"role": "admin"}


@router.post("/login")
async def login(login_request: LoginRequest, request: Request):
    """Register client and return JWT token."""
    sk_key = get_secret_key()
    client_host = request.client.host if request.client else ""
    _check_login_rate_limit(client_host)

    required_invite = get_invite_token()
    if required_invite and not (
        login_request.invite_token and secrets.compare_digest(login_request.invite_token, required_invite)
    ):
        raise HTTPException(status_code=403, detail="Invalid or missing invite token")
    now = datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS)
    config = Config()

    async with get_db_session() as session:
        active_result = await session.execute(
            select(func.count(Client.id)).where(
                Client.last_seen.isnot(None),
                Client.last_seen >= cutoff,
            )
        )
        if (active_result.scalar() or 0) >= config.max_clients:
            raise HTTPException(status_code=429, detail="Server is at capacity")

        client = Client(
            token=None,
            ip=client_host,
            power_score=login_request.power_score,
            last_seen=now,
        )
        session.add(client)
        await session.flush()

        payload = {
            "client_id": client.id,
            "client_ip": client_host,
            "timestamp": int(now.timestamp()),
            "power_score": login_request.power_score,
            "exp": now + datetime.timedelta(hours=JWT_EXPIRY_HOURS),
            "iat": now,
        }
        jwt_token = encode(payload, sk_key, algorithm="HS256")
        client.token = jwt_token
        await session.commit()

    return JSONResponse({"token": jwt_token})
