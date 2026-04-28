"""Atomic nonce allocation for Hyperliquid agent wallets, backed by Redis.

Hyperliquid requires every order from a given agent wallet to carry a
*strictly increasing* nonce (the SDK uses the current millisecond
timestamp). When the coordinator fans out a fill to thousands of
followers at once, each follower needs a unique nonce for that agent
wallet — a naive ``time.time_ns()`` call would collide for any two
orders generated in the same millisecond.

:class:`NonceManager` keeps a per-agent counter in Redis under
``nonce:<agent_address>`` and uses ``INCR`` (atomic) to hand out
monotonic values. The first allocation reseeds the counter to the
current Unix-ms time so the nonce always satisfies Hyperliquid's
"recent timestamp" check; subsequent allocations simply increment.

A pipelined :meth:`get_nonces_batch` allocates N nonces in a single
round-trip so the worst-case fan-out remains O(1) network hops.
"""

from __future__ import annotations

import time
from typing import Any

import structlog

log = structlog.get_logger(__name__)

NONCE_PREFIX = "nonce:"


def _key(agent_address: str) -> str:
    return f"{NONCE_PREFIX}{agent_address}"


def _now_ms() -> int:
    return int(time.time() * 1000)


class NonceManager:
    """Allocates unique, monotonic nonces per agent wallet."""

    def __init__(self, redis_client: Any) -> None:
        self.redis = redis_client

    # ------------------------------------------------------------------
    # Single-address API
    # ------------------------------------------------------------------

    async def get_nonce(self, agent_address: str) -> int:
        """Return the next nonce for ``agent_address``."""
        key = _key(agent_address)
        value = int(await self.redis.incr(key))

        now_ms = _now_ms()
        if value < now_ms:
            # First call (or counter is behind the wall clock): reseed.
            await self.redis.set(key, str(now_ms))
            value = now_ms
        return value

    async def get_current_nonce(self, agent_address: str) -> int | None:
        """Peek at the current nonce without incrementing (debug helper)."""
        raw = await self.redis.get(_key(agent_address))
        return int(raw) if raw is not None else None

    async def reset_nonce(self, agent_address: str) -> None:
        """Drop the counter (e.g. after rotating an agent key)."""
        await self.redis.delete(_key(agent_address))
        log.info("nonce_reset", agent_address=agent_address)

    # ------------------------------------------------------------------
    # Batch API — single Redis round-trip
    # ------------------------------------------------------------------

    async def get_nonces_batch(
        self, agent_addresses: list[str]
    ) -> dict[str, int]:
        """Allocate one nonce per address in ``agent_addresses``.

        Pipelines all ``INCR`` calls so the latency is one round-trip
        regardless of batch size. Counters that are still behind the
        wall clock are reseeded in a second pipelined batch.

        If the same address appears multiple times in the input, the
        underlying counter is still incremented once per occurrence —
        the returned dict keeps the highest allocated value for that
        address.
        """
        if not agent_addresses:
            return {}

        # First round-trip: INCR each requested key.
        pipe = self.redis.pipeline()
        for addr in agent_addresses:
            pipe.incr(_key(addr))
        raw_values = await pipe.execute()
        values = [int(v) for v in raw_values]

        # Reseed any counters that are still behind the wall clock.
        now_ms = _now_ms()
        result: dict[str, int] = {}
        fix_pipe = None
        next_seed = now_ms

        for addr, value in zip(agent_addresses, values, strict=True):
            if value < now_ms:
                if fix_pipe is None:
                    fix_pipe = self.redis.pipeline()
                fix_pipe.set(_key(addr), str(next_seed))
                result[addr] = next_seed
                next_seed += 1  # keep reseeded values unique within the batch
            else:
                result[addr] = value

        if fix_pipe is not None:
            await fix_pipe.execute()

        return result
