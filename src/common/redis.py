"""Async Redis client helpers.

Binary mode (``decode_responses=False``) is used so that callers can
serialize/deserialize values with :mod:`orjson` directly.
"""

from __future__ import annotations

from redis.asyncio import Redis
from redis.asyncio.connection import ConnectionPool


def create_redis(redis_url: str) -> Redis:
    """Create an async Redis client from a URL.

    Parameters
    ----------
    redis_url:
        Redis connection URL, e.g. ``redis://localhost:6379``.
    """
    pool = ConnectionPool.from_url(redis_url, decode_responses=False)
    return Redis(connection_pool=pool)


async def ping_redis(client: Redis) -> bool:
    """Return ``True`` if ``client`` responds to ``PING``."""
    return bool(await client.ping())
