"""Price Monitor Service — defers market-open tasks when price has deviated.

When a worker detects that the current price is too far from the master fill
price, it returns ``status="price_pending"`` and pushes the raw task bytes
onto ``price_monitor:pending``.  This service:

1. Drains that queue and stores tasks in a Redis ZSET keyed by expiry.
2. Every ``check_interval`` seconds, fetches current mid prices from
   Hyperliquid and re-queues tasks whose price condition is now met.
3. Tasks that reach their expiry deadline are failed — a ``CopyResult``
   with ``status="failed"`` / ``error_code="price_monitor_timeout"`` is
   pushed to ``copy:results`` so the normal DB persistence path handles it.

Redis key layout
----------------
``price_monitor:pending``              LIST  — raw task bytes from workers
``price_monitor:tasks``                ZSET  — task_id → expires_at (unix ts)
``price_monitor:task:<task_id>``       STRING — raw task bytes (TTL = window + buffer)
"""

from __future__ import annotations

import asyncio
import time
from decimal import Decimal
from typing import Any

import orjson
import structlog

from src.common.hl_client import HyperliquidClient
from src.common.schemas import CopyResult, CopyTask, result_to_bytes, task_from_bytes, task_to_bytes
from src.coordinator.nonce_manager import NonceManager

log = structlog.get_logger(__name__)

_PENDING_QUEUE = "price_monitor:pending"
_TASKS_ZSET = "price_monitor:tasks"
_TASK_KEY_PREFIX = "price_monitor:task:"
_RESULT_QUEUE = "copy:results"
_TASK_QUEUE = "copy:tasks"
_FOLLOWERS_PREFIX = "followers:master:"

# Extra TTL buffer on the task key beyond the monitor window
_KEY_TTL_BUFFER = 120


class PriceMonitorService:
    """Background loop that defers and re-queues price-deviated market-open tasks."""

    def __init__(
        self,
        redis: Any,
        hl_client: HyperliquidClient,
        nonce_manager: NonceManager,
        window: int = 300,
        check_interval: int = 5,
        max_deviation_bps: int = 50,
    ) -> None:
        self.redis = redis
        self.hl_client = hl_client
        self.nonce_manager = nonce_manager
        self.window = window
        self.check_interval = check_interval
        self.max_deviation_bps = max_deviation_bps
        self.running = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self.running = True
        log.info(
            "price_monitor_starting",
            window=self.window,
            check_interval=self.check_interval,
            max_deviation_bps=self.max_deviation_bps,
        )
        while self.running:
            try:
                await self._drain_pending()
                await self._check_prices()
            except Exception as exc:  # noqa: BLE001
                log.error("price_monitor_loop_error", error=str(exc))
            await asyncio.sleep(self.check_interval)

    async def stop(self) -> None:
        self.running = False

    # ------------------------------------------------------------------
    # Step 1 — drain incoming pending list
    # ------------------------------------------------------------------

    async def _drain_pending(self) -> None:
        """Move tasks from ``price_monitor:pending`` into the monitoring ZSET."""
        now = int(time.time())
        expires_at = now + self.window
        key_ttl = self.window + _KEY_TTL_BUFFER

        while True:
            raw = await self.redis.rpop(_PENDING_QUEUE)
            if raw is None:
                break
            try:
                task = task_from_bytes(raw)
            except Exception as exc:
                log.error("price_monitor_parse_error", error=str(exc))
                continue

            task_id = f"{task.terminal_id}:{task.master_order_id}"

            # Deduplicate: if this (terminal, order) pair is already monitored,
            # skip rather than reset the expiry — the earlier deadline stands.
            exists = await self.redis.exists(f"{_TASK_KEY_PREFIX}{task_id}")
            if exists:
                log.debug(
                    "price_monitor_duplicate_skipped",
                    task_id=task_id,
                    coin=task.coin,
                )
                continue

            await self.redis.set(f"{_TASK_KEY_PREFIX}{task_id}", raw, ex=key_ttl)
            await self.redis.zadd(_TASKS_ZSET, {task_id: float(expires_at)})
            log.info(
                "price_monitor_added",
                task_id=task_id,
                terminal_id=task.terminal_id,
                coin=task.coin,
                master_price=task.master_price,
                expires_at=expires_at,
            )

    # ------------------------------------------------------------------
    # Step 2 — check prices, re-queue or expire
    # ------------------------------------------------------------------

    async def _check_prices(self) -> None:
        """Fetch current mids; re-queue ready tasks, fail expired ones."""
        all_task_ids = await self.redis.zrange(_TASKS_ZSET, 0, -1, withscores=True)
        if not all_task_ids:
            return

        now = int(time.time())

        try:
            mids: dict[str, str] = await self.hl_client.get_all_mids()
        except Exception as exc:
            log.warning("price_monitor_mids_error", error=str(exc))
            return

        max_dev = Decimal(self.max_deviation_bps) / Decimal("10000")

        for task_id_raw, expires_at in all_task_ids:
            task_id = (
                task_id_raw.decode()
                if isinstance(task_id_raw, bytes)
                else task_id_raw
            )
            expires_at = int(expires_at)

            raw = await self.redis.get(f"{_TASK_KEY_PREFIX}{task_id}")
            if not raw:
                # Key expired from Redis — clean up ZSET entry
                await self.redis.zrem(_TASKS_ZSET, task_id)
                continue

            try:
                task = task_from_bytes(raw)
            except Exception as exc:
                log.error("price_monitor_task_parse_error", task_id=task_id, error=str(exc))
                await self._cleanup_task(task_id)
                continue

            # ── Expiry ───────────────────────────────────────────────────
            if now >= expires_at:
                log.warning(
                    "price_monitor_expired",
                    task_id=task_id,
                    terminal_id=task.terminal_id,
                    coin=task.coin,
                    master_price=task.master_price,
                )
                await self._fail_task(task, "price_monitor_timeout")
                await self._cleanup_task(task_id)
                continue

            # ── Price condition ───────────────────────────────────────────
            raw_mid = mids.get(task.coin)
            if not raw_mid:
                continue

            try:
                current = Decimal(str(raw_mid))
                master = Decimal(task.master_price)
                if master <= 0:
                    continue
                deviation = (current - master).copy_abs() / master
            except Exception as exc:
                log.warning("price_monitor_decimal_error", task_id=task_id, error=str(exc))
                continue

            if deviation <= max_dev:
                log.info(
                    "price_monitor_condition_met",
                    task_id=task_id,
                    terminal_id=task.terminal_id,
                    coin=task.coin,
                    master_price=task.master_price,
                    current_price=str(current),
                    deviation_bps=float(deviation * 10000),
                )
                await self._requeue_task(task_id, task)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _requeue_task(self, task_id: str, task: CopyTask) -> None:
        """Allocate a fresh nonce, optionally refresh balance, push to queue."""
        try:
            # Fresh nonce — the original one was never submitted
            new_nonce = await self.nonce_manager.get_nonce(task.agent_address)

            # Refresh balance/margin from Redis follower cache if master_id known
            updated_fields: dict[str, Any] = {"nonce": new_nonce}
            if task.master_id is not None:
                follower_data = await self._refresh_follower_fields(
                    task.master_id, task.terminal_id
                )
                if follower_data:
                    updated_fields.update(follower_data)

            task = task.model_copy(update=updated_fields)
            await self.redis.lpush(_TASK_QUEUE, task_to_bytes(task))
            await self._cleanup_task(task_id)
            log.info(
                "price_monitor_requeued",
                task_id=task_id,
                terminal_id=task.terminal_id,
                coin=task.coin,
                master_order_id=task.master_order_id,
                new_nonce=new_nonce,
            )
        except Exception as exc:
            log.error("price_monitor_requeue_error", task_id=task_id, error=str(exc))

    async def _fail_task(self, task: CopyTask, reason: str) -> None:
        """Push a failed CopyResult to ``copy:results`` for DB persistence."""
        result = CopyResult(
            master_id=task.master_id,
            master_order_id=task.master_order_id,
            terminal_id=task.terminal_id,
            task_type=task.task_type,
            master_oid=task.master_oid,
            status="failed",
            coin=task.coin,
            side=task.side,
            direction=task.direction,
            master_price=task.master_price,
            leverage=task.leverage,
            error_code="price_monitor_timeout",
            error_message=reason,
        )
        await self.redis.lpush(_RESULT_QUEUE, result_to_bytes(result))

    async def _cleanup_task(self, task_id: str) -> None:
        await self.redis.zrem(_TASKS_ZSET, task_id)
        await self.redis.delete(f"{_TASK_KEY_PREFIX}{task_id}")

    async def _refresh_follower_fields(
        self, master_id: int, terminal_id: int
    ) -> dict[str, Any] | None:
        """Return updated balance/margin_used from the Redis follower cache."""
        try:
            raw = await self.redis.hget(
                f"{_FOLLOWERS_PREFIX}{master_id}", str(terminal_id)
            )
            if not raw:
                return None
            follower: dict = orjson.loads(raw)
            result: dict[str, Any] = {}
            if "balance" in follower:
                result["balance"] = follower["balance"]
            if "margin_used" in follower:
                result["margin_used"] = follower["margin_used"]
            return result or None
        except Exception as exc:
            log.warning(
                "price_monitor_balance_refresh_error",
                master_id=master_id,
                terminal_id=terminal_id,
                error=str(exc),
            )
            return None

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    async def get_pending_count(self) -> int:
        try:
            return await self.redis.zcard(_TASKS_ZSET)
        except Exception:
            return 0
