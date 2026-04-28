"""Backfill fee and closed_pnl for filled TerminalOrder rows.

The exchange /exchange response for a market fill contains only avgPx and
totalSz — fee and closedPnl are only available through the userFillsByTime
endpoint.  FillEnricher polls ``copy:fills:pending``, fetches the matching
fill from the exchange, and patches the TerminalOrder row in-place.

If the fill isn't visible yet (race between order execution and exchange
indexing), the task is re-queued with exponential backoff.  After
MAX_ATTEMPTS the task is dropped and the row keeps fee/closed_pnl = 0.
"""

from __future__ import annotations

import asyncio
import time
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.common.crypto import decrypt_key
from src.common.exchange.pool import ExchangeClientPool
from src.common.models import TerminalOrder
from src.common.schemas import (
    FillEnrichTask,
    HyperliquidFill,
    enrich_task_from_bytes,
    enrich_task_to_bytes,
)

log = structlog.get_logger(__name__)

FILL_ENRICH_QUEUE = "copy:fills:pending"
MAX_ATTEMPTS = 10
# Delay before each retry attempt (indexed by attempt number after failure).
_RETRY_DELAYS_MS = [2_000, 5_000, 10_000, 20_000, 30_000, 60_000, 60_000, 60_000, 60_000, 60_000]
IDLE_SLEEP_S = 0.5
ERROR_BACKOFF_S = 1.0


class FillEnricher:
    """Background loop that backfills fee/closed_pnl for filled TerminalOrders."""

    def __init__(
        self,
        redis_client: Any,
        session_factory: async_sessionmaker,
        exchange_pool: ExchangeClientPool,
        encryption_key: str,
    ) -> None:
        self.redis = redis_client
        self.session_factory = session_factory
        self.exchange_pool = exchange_pool
        self.encryption_key = encryption_key
        self.running = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self.running = True
        log.info("fill_enricher_starting")
        while self.running:
            try:
                await self._process_one()
            except Exception as exc:  # noqa: BLE001
                log.error("fill_enricher_loop_error", error=str(exc))
                await asyncio.sleep(ERROR_BACKOFF_S)

    async def stop(self) -> None:
        self.running = False

    # ------------------------------------------------------------------
    # Core loop
    # ------------------------------------------------------------------

    async def _process_one(self) -> None:
        raw = await self.redis.rpop(FILL_ENRICH_QUEUE)
        if raw is None:
            await asyncio.sleep(IDLE_SLEEP_S)
            return

        task = enrich_task_from_bytes(raw)
        now_ms = int(time.time() * 1000)

        if task.next_try_ms > now_ms:
            # Not yet time — push back to the left (will be consumed last)
            # and yield briefly so the event loop can process other work.
            await self.redis.lpush(FILL_ENRICH_QUEUE, raw)
            await asyncio.sleep(0.1)
            return

        fills = await self._fetch_fills(task)
        if fills is None:
            # Exchange call failed — retry later.
            await self._requeue(task)
            return

        matched = self._match_fill(fills, task)
        if matched is None:
            log.debug(
                "fill_not_found_yet",
                terminal_order_id=task.terminal_order_id,
                hl_order_id=task.hl_order_id,
                coin=task.coin,
                attempt=task.attempt,
            )
            await self._requeue(task)
            return

        await self._patch_db(task, matched)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _fetch_fills(self, task: FillEnrichTask) -> list[dict] | None:
        try:
            private_key = decrypt_key(task.agent_key_encrypted, self.encryption_key)
            platform_config = dict(task.platform_config or {})
            if task.platform == "asterdex":
                platform_config["signer"] = task.agent_address
                platform_config["private_key"] = private_key
                platform_config["user"] = task.wallet_address
            client = self.exchange_pool.get(task.platform, platform_config)
            return await client.get_user_fills_by_time(
                task.wallet_address, task.start_time_ms
            )
        except Exception as exc:
            log.warning(
                "fill_fetch_error",
                terminal_order_id=task.terminal_order_id,
                attempt=task.attempt,
                error=str(exc),
            )
            return None

    @staticmethod
    def _match_fill(
        fills: list[dict], task: FillEnrichTask
    ) -> HyperliquidFill | None:
        for fill_dict in fills:
            try:
                fill = HyperliquidFill.model_validate(fill_dict)
                if fill.oid == task.hl_order_id and fill.coin == task.coin:
                    return fill
            except Exception:
                continue
        return None

    async def _patch_db(self, task: FillEnrichTask, fill: HyperliquidFill) -> None:
        async with self.session_factory() as session:
            try:
                await session.execute(
                    update(TerminalOrder)
                    .where(TerminalOrder.id == task.terminal_order_id)
                    .where(TerminalOrder.fee == Decimal("0"))  # idempotent guard
                    .values(
                        fee=Decimal(fill.fee),
                        closed_pnl=Decimal(fill.closed_pnl),
                    )
                )
                await session.commit()
                log.info(
                    "fill_enriched",
                    terminal_order_id=task.terminal_order_id,
                    fee=fill.fee,
                    closed_pnl=fill.closed_pnl,
                    attempt=task.attempt,
                )
            except Exception as exc:
                await session.rollback()
                log.error(
                    "fill_enrich_db_error",
                    terminal_order_id=task.terminal_order_id,
                    error=str(exc),
                )
                await self._requeue(task)

    async def _requeue(self, task: FillEnrichTask) -> None:
        if task.attempt >= MAX_ATTEMPTS - 1:
            log.warning(
                "fill_enrich_exhausted",
                terminal_order_id=task.terminal_order_id,
                hl_order_id=task.hl_order_id,
                coin=task.coin,
            )
            return
        task.attempt += 1
        task.next_try_ms = int(time.time() * 1000) + _RETRY_DELAYS_MS[task.attempt]
        await self.redis.lpush(FILL_ENRICH_QUEUE, enrich_task_to_bytes(task))
