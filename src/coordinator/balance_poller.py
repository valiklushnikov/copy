"""Periodic balance + leverage poller for follower terminals.

Every ``poll_interval`` seconds the poller:

1. Reads all active / error-state terminals from PostgreSQL, along with
   the leverage configured by each master.
2. Walks the terminal list in batches of ``POLL_BATCH_SIZE`` and
   fires ``clearinghouseState`` calls in parallel.
3. For each response it extracts ``balance`` and ``margin_used`` from
   ``marginSummary`` and flags any per-coin leverage that differs from
   the master (actual ``updateLeverage`` is issued by the coordinator
   on the next copy event — we only *detect* drift here).
4. Writes the new balance/margin to the ``terminals`` table and
   refreshes the Redis follower cache in place (preserving the other
   fields written by :mod:`src.coordinator.cache_sync`).

The poller cooperates with the hot copy path via ``copy_event``. If the
caller passes an :class:`asyncio.Event`, the poller waits on it before
starting each batch. The copy code can ``.clear()`` the event while
fan-out is in flight and ``.set()`` it again when done, ensuring the
poller never contends with the latency-critical order path.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import orjson
import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.common.crypto import DecryptionError, decrypt_key
from src.common.exchange.pool import ExchangeClientPool
from src.common.models import Master, Terminal

log = structlog.get_logger(__name__)

FOLLOWERS_PREFIX = "followers:master:"

POLL_BATCH_SIZE = 50           # parallel clearinghouseState calls per batch
RATE_LIMIT_DELAY = 0.15        # seconds between batches (HL rate budget)
ERROR_BACKOFF_S = 5


def followers_key(master_id: int) -> str:
    return f"{FOLLOWERS_PREFIX}{master_id}"


class BalancePoller:
    """Polls follower balances on an interval, yields to copy events."""

    def __init__(
        self,
        redis_client: Any,
        session_factory: async_sessionmaker,
        exchange_pool: ExchangeClientPool,
        poll_interval: int = 300,
        copy_event: asyncio.Event | None = None,
        encryption_key: str = "",
    ) -> None:
        self.redis = redis_client
        self.session_factory = session_factory
        self.exchange_pool = exchange_pool
        self.poll_interval = poll_interval
        self.copy_event = copy_event  # set() = free to poll, clear() = wait
        self.encryption_key = encryption_key
        self.running = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self.running = True
        log.info("balance_poller_starting", interval=self.poll_interval)
        while self.running:
            try:
                await asyncio.sleep(self.poll_interval)
                if self.running:
                    await self.poll_all()
            except Exception as exc:  # noqa: BLE001 — never kill the loop
                log.error("balance_poll_error", error=str(exc))
                await asyncio.sleep(ERROR_BACKOFF_S)

    async def stop(self) -> None:
        self.running = False

    # ------------------------------------------------------------------
    # Main pass
    # ------------------------------------------------------------------

    async def poll_all(self) -> None:
        """Poll every active/error terminal once and persist the results."""
        started = time.perf_counter()

        async with self.session_factory() as session:
            result = await session.execute(
                select(Terminal).where(Terminal.status.in_(["active", "error"]))
            )
            terminals: list[Terminal] = list(result.scalars().all())

            master_leverages: dict[int, int] = {}
            for master_id in {t.master_id for t in terminals}:
                master = await session.get(Master, master_id)
                if master is not None:
                    master_leverages[master_id] = master.leverage

        if not terminals:
            log.info("balance_poll_no_terminals")
            return

        log.info("balance_poll_start", terminals=len(terminals))

        updated = 0
        leverage_fixed = 0

        for i in range(0, len(terminals), POLL_BATCH_SIZE):
            # Yield the hot path: wait if the copy event has been cleared.
            if self.copy_event is not None and not self.copy_event.is_set():
                log.debug("balance_poll_yielding_to_copy")
                await self.copy_event.wait()

            batch = terminals[i : i + POLL_BATCH_SIZE]
            poll_tasks = [
                self._poll_one(t, master_leverages.get(t.master_id)) for t in batch
            ]
            results = await asyncio.gather(*poll_tasks, return_exceptions=True)

            db_updates: list[tuple[int, int, dict[str, str]]] = []
            redis_updates: list[tuple[int, int, dict[str, str]]] = []

            for terminal, result in zip(batch, results, strict=True):
                if isinstance(result, Exception):
                    log.error(
                        "poll_terminal_error",
                        terminal_id=terminal.id,
                        error=str(result),
                    )
                    continue
                if result is None:
                    continue

                balance_data, lev_fixed = result
                db_updates.append((terminal.id, terminal.master_id, balance_data))
                redis_updates.append(
                    (terminal.id, terminal.master_id, balance_data)
                )
                updated += 1
                if lev_fixed:
                    leverage_fixed += 1

            if db_updates:
                await self._update_db(db_updates)
            if redis_updates:
                await self._update_redis_cache(redis_updates)

            await asyncio.sleep(RATE_LIMIT_DELAY)

        elapsed_ms = round((time.perf_counter() - started) * 1000)
        log.info(
            "balance_poll_done",
            terminals=len(terminals),
            updated=updated,
            leverage_fixed=leverage_fixed,
            elapsed_ms=elapsed_ms,
        )

    # ------------------------------------------------------------------
    # Per-terminal poll
    # ------------------------------------------------------------------

    async def _poll_one(
        self,
        terminal: Terminal,
        master_leverage: int | None,
    ) -> tuple[dict[str, str], bool] | None:
        """Fetch clearinghouseState, extract balance + leverage drift.

        Returns ``(balance_data, leverage_mismatch_detected)`` or ``None``
        if the exchange call failed.
        """
        config = dict(terminal.platform_config or {})
        if terminal.platform == "asterdex":
            if not self.encryption_key:
                log.warning("asterdex_no_encryption_key", terminal_id=terminal.id)
                return None
            try:
                private_key = decrypt_key(terminal.agent_key_encrypted, self.encryption_key)
            except DecryptionError as exc:
                log.error("asterdex_key_decrypt_error", terminal_id=terminal.id, error=str(exc))
                return None
            config["signer"] = terminal.agent_address
            config["private_key"] = private_key
            config["user"] = terminal.wallet_address
        client = self.exchange_pool.get(terminal.platform, config)
        try:
            state = await client.get_clearinghouse_state(terminal.wallet_address)
        except Exception as exc:
            log.error("clearinghouse_error", terminal_id=terminal.id, error=str(exc))
            return None

        margin = state.get("marginSummary", {}) or {}
        account_value = margin.get("accountValue", "0")

        # If the perps balance is zero, ask spot (only for platforms
        # that support get_spot_balance; the rest will return None).
        if float(account_value) == 0:
            spot = await client.get_spot_balance(terminal.wallet_address)
            if spot:
                account_value = spot
                log.debug(
                    "using_spot_balance",
                    terminal_id=terminal.id,
                    platform=terminal.platform,
                    balance=account_value,
                )

        position_sizes: dict[str, str] = {}
        leverage_mismatch = False

        for pos in state.get("assetPositions", []) or []:
            position = pos.get("position") or {}
            coin = position.get("coin")
            szi = position.get("szi", "0")
            if coin:
                position_sizes[coin] = str(szi)

            lev = position.get("leverage") or {}
            if master_leverage is not None:
                try:
                    current_lev = int(lev.get("value", 0))
                except (TypeError, ValueError):
                    continue
                if current_lev != 0 and current_lev != master_leverage:
                    log.warning(
                        "leverage_mismatch",
                        terminal_id=terminal.id,
                        coin=coin,
                        current=current_lev,
                        expected=master_leverage,
                    )
                    leverage_mismatch = True

        balance_data = {
            "balance": account_value,
            "margin_used": str(margin.get("totalMarginUsed", "0")),
            "position_sizes": position_sizes,
        }

        return balance_data, leverage_mismatch

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    async def _update_db(
        self, updates: list[tuple[int, int, dict[str, str]]]
    ) -> None:
        """Write ``balance`` / ``margin_used`` / ``last_balance_update`` rows."""
        async with self.session_factory() as session:
            try:
                now = datetime.now(timezone.utc)
                for terminal_id, _master_id, data in updates:
                    await session.execute(
                        update(Terminal)
                        .where(Terminal.id == terminal_id)
                        .values(
                            balance=Decimal(data["balance"]),
                            margin_used=Decimal(data["margin_used"]),
                            last_balance_update=now,
                        )
                    )
                await session.commit()
            except Exception as exc:  # noqa: BLE001 — log and continue
                await session.rollback()
                log.error("balance_db_update_error", error=str(exc))

    async def _update_redis_cache(
        self, updates: list[tuple[int, int, dict[str, str]]]
    ) -> None:
        """Patch ``balance`` + ``margin_used`` + ``position_sizes`` in-place.

        Publishes ``follower_change:{terminal_id}`` when position_sizes changes
        so the reconciliation event-driven loop can react within seconds rather
        than waiting for the next full sweep.
        """
        pipe = self.redis.pipeline()
        changed: list[tuple[int, int]] = []

        for terminal_id, master_id, data in updates:
            key = followers_key(master_id)
            raw = await self.redis.hget(key, str(terminal_id))
            if raw is None:
                continue
            try:
                current = orjson.loads(raw)
            except orjson.JSONDecodeError:
                continue
            new_positions = data.get("position_sizes", {})
            if current.get("position_sizes") != new_positions:
                changed.append((terminal_id, master_id))
            current["balance"] = data["balance"]
            current["margin_used"] = data["margin_used"]
            current["position_sizes"] = new_positions
            pipe.hset(key, str(terminal_id), orjson.dumps(current))

        await pipe.execute()

        if changed:
            pub_pipe = self.redis.pipeline()
            for terminal_id, master_id in changed:
                pub_pipe.publish(
                    f"follower_change:{terminal_id}",
                    orjson.dumps({"master_id": master_id}),
                )
            await pub_pipe.execute()
