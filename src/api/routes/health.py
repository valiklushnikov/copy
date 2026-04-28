"""``/api/v1/health*`` endpoints.

Two levels of detail:

* :func:`health_check` — public ``/health``. Returns whether the server
  and Redis are responding. Cheap, safe for uptime monitors.
* :func:`health_detailed` — admin-gated ``/health/detailed``. Adds
  PostgreSQL status, queue depths, and a list of worker heartbeats.
"""

from __future__ import annotations

import time
from typing import Any

import structlog
from fastapi import APIRouter, Depends
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_db, get_redis, require_admin
from src.common.models import Terminal, User

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/v1", tags=["health"])


@router.get("/health")
async def health_check(redis: Any = Depends(get_redis)) -> dict[str, Any]:
    """Shallow liveness probe — server + Redis reachability."""
    try:
        await redis.ping()
        redis_ok = True
    except Exception:  # noqa: BLE001 — surface as a health flag, not 500
        redis_ok = False

    return {
        "status": "ok" if redis_ok else "degraded",
        "redis": redis_ok,
        "timestamp": int(time.time()),
    }


@router.get("/health/detailed")
async def health_detailed(
    redis: Any = Depends(get_redis),
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only view of every subsystem's state + queue / worker data."""
    # --- Redis ---
    try:
        await redis.ping()
        redis_ok = True
    except Exception:  # noqa: BLE001
        redis_ok = False

    # --- PostgreSQL ---
    db_ok = False
    terminals_active = terminals_error = terminals_total = 0
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
        rows = await db.execute(
            select(Terminal.status, func.count().label("cnt"))
            .group_by(Terminal.status)
        )
        for row in rows:
            terminals_total += row.cnt
            if row.status == "active":
                terminals_active = row.cnt
            elif row.status == "error":
                terminals_error = row.cnt
    except Exception:  # noqa: BLE001
        pass

    # --- Queue depths ---
    if redis_ok:
        tasks_count = await redis.llen("copy:tasks")
        urgent_count = await redis.llen("copy:tasks:urgent")
        results_count = await redis.llen("copy:results")
    else:
        tasks_count = urgent_count = results_count = -1

    # --- Worker heartbeats via SCAN ---
    workers: list[dict[str, Any]] = []
    if redis_ok:
        cursor: int | bytes = 0
        while True:
            cursor, keys = await redis.scan(
                cursor=cursor, match="worker:*:heartbeat", count=100
            )
            for raw_key in keys:
                key_str = (
                    raw_key.decode() if isinstance(raw_key, (bytes, bytearray)) else raw_key
                )
                val = await redis.get(raw_key)
                ttl = await redis.ttl(raw_key)
                try:
                    last_heartbeat = int(val) if val is not None else 0
                except (TypeError, ValueError):
                    last_heartbeat = 0
                parts = key_str.split(":")
                worker_id = parts[1] if len(parts) >= 2 else key_str
                workers.append(
                    {
                        "id": worker_id,
                        "last_heartbeat": last_heartbeat,
                        "ttl": int(ttl),
                        "alive": int(ttl) > 0,
                    }
                )
            if int(cursor) == 0:
                break

    return {
        "status": "ok" if (redis_ok and db_ok) else "degraded",
        "redis": redis_ok,
        "database": db_ok,
        "queues": {
            "tasks": tasks_count,
            "urgent": urgent_count,
            "results": results_count,
        },
        "workers": workers,
        "workers_alive": sum(1 for w in workers if w["alive"]),
        "terminals": {
            "active": terminals_active,
            "error": terminals_error,
            "total": terminals_total,
        },
        "timestamp": int(time.time()),
    }
