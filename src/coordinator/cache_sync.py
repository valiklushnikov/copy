"""Periodic sync of the coordinator's Redis hot caches from PostgreSQL.

Two caches are maintained:

* ``followers:master:<id>`` — HASH of ``terminal_id → follower_json`` for
  every *effectively* active follower subscribing to that master.
* ``meta:<coin>`` — JSON blob with ``asset_index``, ``sz_decimals``,
  ``max_leverage`` for each Hyperliquid perp instrument.

:class:`CacheSync.sync_followers` reads the ``terminals`` table, filters
out rows that are disabled, have an expired agent key, have an expired
subscription, or have tripped the error circuit-breaker, then rewrites
the entire ``followers:master:*`` namespace in a single Redis pipeline.

:class:`CacheSync.sync_meta` fetches the perp universe from Hyperliquid
and writes one JSON blob per coin.

Two instantaneous helpers (:meth:`add_terminal` and
:meth:`remove_terminal`) let the API reflect user actions (enable /
disable) without waiting for the next sync tick.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any

import orjson
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.common.hl_client import HyperliquidClient
from src.common.models import Terminal

log = structlog.get_logger(__name__)

FOLLOWERS_PREFIX = "followers:master:"
META_PREFIX = "meta:"
ERROR_LIMIT = 10
SCAN_COUNT = 100
ERROR_BACKOFF_S = 5


def followers_key(master_id: int) -> str:
    return f"{FOLLOWERS_PREFIX}{master_id}"


def meta_key(coin: str) -> str:
    return f"{META_PREFIX}{coin}"


class CacheSync:
    """Syncs follower and meta caches between PostgreSQL and Redis."""

    def __init__(
        self,
        redis_client: Any,
        session_factory: async_sessionmaker,
        hl_client: HyperliquidClient,
        sync_interval: int = 60,
    ) -> None:
        self.redis = redis_client
        self.session_factory = session_factory
        self.hl_client = hl_client
        self.sync_interval = sync_interval
        self.running = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Run an immediate sync, then loop on ``sync_interval``."""
        self.running = True
        log.info("cache_sync_starting", interval=self.sync_interval)

        await self.sync_all()

        while self.running:
            try:
                await asyncio.sleep(self.sync_interval)
                if self.running:
                    await self.sync_all()
            except Exception as exc:  # noqa: BLE001 — never let the loop die
                log.error("cache_sync_error", error=str(exc))
                await asyncio.sleep(ERROR_BACKOFF_S)

    async def stop(self) -> None:
        self.running = False

    async def sync_all(self) -> None:
        """Full pass: followers + instrument meta."""
        started = time.perf_counter()
        await self.sync_followers()
        await self.sync_meta()
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        log.info("cache_sync_done", elapsed_ms=elapsed_ms)

    # ------------------------------------------------------------------
    # Followers
    # ------------------------------------------------------------------

    async def sync_followers(self) -> None:
        """Rebuild ``followers:master:*`` keys from the ``terminals`` table."""
        now = datetime.now(timezone.utc)

        async with self.session_factory() as session:
            query = select(Terminal).where(Terminal.status == "active")
            result = await session.execute(query)
            terminals: list[Terminal] = list(result.scalars().all())

        filtered = {"expired_key": 0, "expired_sub": 0, "error_limit": 0}
        active: list[Terminal] = []
        for t in terminals:
            if t.agent_key_expires_at is not None and t.agent_key_expires_at < now:
                filtered["expired_key"] += 1
                continue
            if (
                t.subscription_expires_at is not None
                and t.subscription_expires_at < now
            ):
                filtered["expired_sub"] += 1
                continue
            if t.error_count >= ERROR_LIMIT:
                filtered["error_limit"] += 1
                continue
            active.append(t)

        # Group by master_id into per-HASH field maps.
        by_master: dict[int, dict[str, bytes]] = {}
        for t in active:
            by_master.setdefault(t.master_id, {})[str(t.id)] = orjson.dumps(
                {
                    "wallet_address": t.wallet_address,
                    "agent_address": t.agent_address,
                    "agent_key_encrypted": t.agent_key_encrypted,
                    "amount": str(t.amount),
                    "ratio": t.ratio,
                    "balance": str(t.balance),
                    "margin_used": str(t.margin_used),
                    # position_sizes is maintained by the balance poller; start empty.
                    "position_sizes": {},
                    "platform": t.platform,
                    "platform_config": t.platform_config or {},
                }
            )

        # Collect every existing followers:master:* key, then rewrite in one pipeline.
        existing_keys = await self._scan_keys(f"{FOLLOWERS_PREFIX}*")

        pipe = self.redis.pipeline()
        for key in existing_keys:
            pipe.delete(key)
        for master_id, followers in by_master.items():
            if followers:
                pipe.hset(followers_key(master_id), mapping=followers)
        await pipe.execute()

        log.info(
            "followers_synced",
            total_terminals=len(terminals),
            active=len(active),
            masters=len(by_master),
            filtered=filtered,
        )

    async def _scan_keys(self, pattern: str) -> list[bytes]:
        """Collect all Redis keys matching ``pattern`` via SCAN."""
        keys: list[bytes] = []
        cursor: int | bytes = 0
        while True:
            cursor, batch = await self.redis.scan(
                cursor=cursor, match=pattern, count=SCAN_COUNT
            )
            keys.extend(batch)
            if int(cursor) == 0:
                break
        return keys

    # ------------------------------------------------------------------
    # Meta
    # ------------------------------------------------------------------

    async def sync_meta(self) -> None:
        """Pull the perp universe from Hyperliquid and cache per-coin JSON."""
        try:
            meta = await self.hl_client.get_meta()
        except Exception as exc:  # noqa: BLE001 — keep the loop running
            log.error("meta_sync_error", error=str(exc))
            return

        universe = meta.get("universe", []) or []
        pipe = self.redis.pipeline()
        for i, asset in enumerate(universe):
            name = asset.get("name")
            if not name:
                continue
            payload = orjson.dumps(
                {
                    "asset_index": i,
                    "sz_decimals": asset.get("szDecimals", 5),
                    "max_leverage": asset.get("maxLeverage", 20),
                }
            )
            pipe.set(meta_key(name), payload)
        await pipe.execute()
        log.info("meta_synced", instruments=len(universe))

    # ------------------------------------------------------------------
    # Instant helpers (API callbacks)
    # ------------------------------------------------------------------

    async def remove_terminal(self, terminal_id: int, master_id: int) -> None:
        """Drop a single follower from the cache immediately."""
        await self.redis.hdel(followers_key(master_id), str(terminal_id))
        log.info(
            "terminal_removed_from_cache",
            terminal_id=terminal_id,
            master_id=master_id,
        )

    async def add_terminal(
        self,
        terminal_id: int,
        master_id: int,
        data: dict[str, Any],
    ) -> None:
        """Insert a single follower into the cache immediately."""
        await self.redis.hset(
            followers_key(master_id),
            str(terminal_id),
            orjson.dumps(data),
        )
        log.info(
            "terminal_added_to_cache",
            terminal_id=terminal_id,
            master_id=master_id,
        )
