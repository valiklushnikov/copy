"""Shared FastAPI dependencies for the CopyTrade panel + box API.

Wiring of long-lived resources (DB session factory, Redis client,
settings) is explicit: call :func:`init_deps` once at app startup with
the already-constructed objects. The dependencies below look them up
via module-level globals so individual routes remain thin and testable.

Auth flavors:

* :func:`get_current_user` + :func:`require_admin` / :func:`require_trader`
  — JWT-based panel auth for admin / trader users.
* :func:`get_current_box` — opaque API token auth for B2B boxes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import structlog
from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.api.auth import TokenPayload, decode_jwt
from src.common.models import Box, User

log = structlog.get_logger(__name__)

# FastAPI security scheme — ``auto_error=False`` so we can return a
# consistent 401 ourselves instead of FastAPI's default 403.
bearer_scheme = HTTPBearer(auto_error=False)


# ---------------------------------------------------------------------------
# Global resource holders (populated at app startup)
# ---------------------------------------------------------------------------

_session_factory: async_sessionmaker | None = None
_redis_client: Any = None
_settings: Any = None
_hl_client: Any = None


def init_deps(
    session_factory: async_sessionmaker,
    redis_client: Any,
    settings: Any,
    hl_client: Any = None,
) -> None:
    """Bind the shared resources used by every dependency below.

    Must be called once during FastAPI startup (e.g. in a ``lifespan``
    context). Safe to call again in tests to re-bind. ``hl_client`` is
    optional — only the trading routes actually need it.
    """
    global _session_factory, _redis_client, _settings, _hl_client
    _session_factory = session_factory
    _redis_client = redis_client
    _settings = settings
    _hl_client = hl_client


def init_hl_client(client: Any) -> None:
    """Bind (or re-bind) the shared :class:`HyperliquidClient`."""
    global _hl_client
    _hl_client = client


def reset_deps() -> None:
    """Undo :func:`init_deps` — intended for test teardown."""
    global _session_factory, _redis_client, _settings, _hl_client
    _session_factory = None
    _redis_client = None
    _settings = None
    _hl_client = None


# ---------------------------------------------------------------------------
# Resource dependencies
# ---------------------------------------------------------------------------


async def get_db() -> AsyncIterator[AsyncSession]:
    """Yield a transactional :class:`AsyncSession` per request.

    Commits on successful exit, rolls back on any exception, and always
    closes the session.
    """
    if _session_factory is None:
        raise HTTPException(status_code=500, detail="Database not initialized")
    async with _session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_redis() -> Any:
    """Return the shared async Redis client."""
    if _redis_client is None:
        raise HTTPException(status_code=500, detail="Redis not initialized")
    return _redis_client


async def get_hl_client() -> Any:
    """Return the shared :class:`HyperliquidClient`."""
    if _hl_client is None:
        raise HTTPException(
            status_code=500, detail="Hyperliquid client not initialized"
        )
    return _hl_client


# ---------------------------------------------------------------------------
# Panel auth — JWT bearer
# ---------------------------------------------------------------------------


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Validate the bearer JWT and return the backing :class:`User` row."""
    if credentials is None:
        raise HTTPException(status_code=401, detail="Not authenticated")

    if _settings is None:
        raise HTTPException(status_code=500, detail="Settings not initialized")

    payload = decode_jwt(credentials.credentials, _settings.jwt_secret)
    if payload is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    try:
        token_data = TokenPayload(**payload)
    except Exception as exc:  # noqa: BLE001 — any validation error → 401
        raise HTTPException(status_code=401, detail="Invalid token payload") from exc

    user = await db.get(User, token_data.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="User not found")
    if user.status != "active":
        raise HTTPException(status_code=403, detail="User is disabled")
    if user.role != token_data.role:
        raise HTTPException(status_code=401, detail="Token role mismatch, please re-login")

    return user


async def require_admin(user: User = Depends(get_current_user)) -> User:
    """Allow only users with ``role="admin"``."""
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


async def require_trader(user: User = Depends(get_current_user)) -> User:
    """Allow only users with ``role="trader"``."""
    if user.role != "trader":
        raise HTTPException(status_code=403, detail="Trader access required")
    return user


# ---------------------------------------------------------------------------
# Box auth — opaque API token
# ---------------------------------------------------------------------------


async def get_current_box(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: AsyncSession = Depends(get_db),
) -> Box:
    """Validate the ``Authorization: Bearer <box_token>`` header."""
    if not authorization:
        raise HTTPException(status_code=401, detail="Not authenticated")

    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Invalid authorization format")
    token = parts[1]

    result = await db.execute(select(Box).where(Box.token == token))
    box = result.scalar_one_or_none()
    if box is None:
        raise HTTPException(status_code=401, detail="Invalid API token")
    if box.status != "active":
        raise HTTPException(status_code=403, detail="Box is disabled")

    return box
