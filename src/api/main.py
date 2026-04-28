"""FastAPI entry point — mounts every route, handles startup/shutdown.

Run in development with::

    uvicorn src.api.main:app --reload --port 8000

The :func:`lifespan` context wires together every long-lived resource
(PostgreSQL engine, Redis client, Hyperliquid HTTP client) and hands
them off to the shared deps module. Tests bypass the lifespan entirely
and call :func:`src.api.deps.init_deps` directly with mocked
resources.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import deps as api_deps
from src.api.auth import (
    LoginRequest,
    LoginResponse,
    create_jwt,
    verify_password,
)
from src.api.deps import get_db, init_deps, reset_deps
from src.api.routes.boxes import router as boxes_router
from src.api.routes.health import router as health_router
from src.api.routes.instruments import router as instruments_router
from src.api.routes.masters import router as masters_router
from src.api.routes.terminals import router as terminals_router
from src.api.routes.trades import router as trades_router
from src.api.routes.trading import router as trading_router
from src.api.routes.users import router as users_router
from src.common.config import get_settings
from src.common.database import create_engine, create_session_factory
from src.common.hl_client import HyperliquidClient
from src.common.models import Base, User
from src.common.redis import create_redis, ping_redis

log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Wire + tear down every shared resource."""
    log.info("api_starting")

    settings = get_settings()

    engine = create_engine(settings.database_url)
    # Ensure tables exist (idempotent — no-op if already created).
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = create_session_factory(engine)

    redis = create_redis(settings.redis_url)
    await ping_redis(redis)

    hl_client = HyperliquidClient(settings.hl_base_url)

    init_deps(
        session_factory=session_factory,
        redis_client=redis,
        settings=settings,
        hl_client=hl_client,
    )
    log.info("api_started")

    try:
        yield
    finally:
        log.info("api_stopping")
        try:
            await hl_client.close()
        except Exception as exc:  # noqa: BLE001 — best-effort teardown
            log.error("hl_client_close_error", error=str(exc))
        try:
            await redis.aclose()
        except Exception as exc:  # noqa: BLE001
            log.error("redis_close_error", error=str(exc))
        try:
            await engine.dispose()
        except Exception as exc:  # noqa: BLE001
            log.error("engine_dispose_error", error=str(exc))
        reset_deps()
        log.info("api_stopped")


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="CopyTrade API",
    version="0.1.0",
    description="B2B copy-trading system for Hyperliquid",
    lifespan=lifespan,
)

# Broad CORS for now — the Vue3 panel and B2B clients hit this from many origins.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router)
app.include_router(terminals_router)
app.include_router(masters_router)
app.include_router(trades_router)
app.include_router(trading_router)
app.include_router(instruments_router)
app.include_router(boxes_router)
app.include_router(users_router)


# ---------------------------------------------------------------------------
# Auth: login
# ---------------------------------------------------------------------------


@app.post("/api/v1/auth/login", response_model=LoginResponse)
async def login(
    body: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    """Panel login — returns a short-lived JWT on success."""
    result = await db.execute(select(User).where(User.email == body.email))
    user = result.scalar_one_or_none()

    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if user.status != "active":
        raise HTTPException(status_code=403, detail="User is disabled")

    settings = api_deps._settings
    if settings is None or not getattr(settings, "jwt_secret", None):
        raise HTTPException(status_code=500, detail="JWT secret not configured")

    token = create_jwt(
        payload={"user_id": user.id, "role": user.role, "email": user.email},
        secret=settings.jwt_secret,
    )
    return LoginResponse(
        access_token=token,
        user_id=user.id,
        role=user.role,
        name=user.name,
    )


# ---------------------------------------------------------------------------
# Vue3 panel (SPA) — mounted only if built assets exist
# ---------------------------------------------------------------------------

panel_dist = Path(__file__).parent.parent.parent / "panel" / "dist"

if panel_dist.exists():
    app.mount(
        "/panel/assets",
        StaticFiles(directory=panel_dist / "assets"),
        name="panel-assets",
    )

    @app.get("/panel/{path:path}")
    async def serve_panel(path: str) -> FileResponse:
        """SPA fallback — every /panel/* path returns index.html."""
        index = panel_dist / "index.html"
        if index.exists():
            return FileResponse(index)
        raise HTTPException(status_code=404, detail="Panel not built")


# ---------------------------------------------------------------------------
# Root
# ---------------------------------------------------------------------------


@app.get("/")
async def root() -> dict[str, str]:
    return {
        "message": "CopyTrade API",
        "docs": "/docs",
        "panel": "/panel/",
    }
