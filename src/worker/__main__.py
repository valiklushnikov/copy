"""CopyTrade worker — pulls tasks from Redis, executes, pushes results.

Lifecycle::

    Worker(settings).start()
        ├── _heartbeat_loop()  — every 5 s, SET worker:<id>:heartbeat ex=15
        └── _work_loop()       — RPOP batches → asyncio.gather → LPUSH results

The work loop:
1. Tries to drain up to ``concurrency`` tasks non-blockingly via RPOP
   (urgent queue first, then the regular one).
2. If the queue was empty it BRPOPs with a 5 s timeout to avoid spinning.
3. Executes the batch concurrently through :class:`TaskExecutor.execute`.
4. Pipes all :class:`CopyResult`\\ s into the result queue in one round trip.

The loop never lets an exception kill the worker — every error is
logged and the loop sleeps briefly before retrying.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import structlog

from src.common.config import Settings, get_settings
from src.common.exchange import ExchangeClientPool
from src.common.rate_limiter import configure_default_limiter
from src.common.redis import create_redis, ping_redis
from src.common.schemas import CopyResult, CopyTask, result_to_bytes, task_from_bytes, task_to_bytes
from src.worker.executor import TaskExecutor

log = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Redis key layout
# ---------------------------------------------------------------------------

TASK_QUEUE = "copy:tasks"           # main task queue (open orders)
URGENT_QUEUE = "copy:tasks:urgent"  # priority queue (close orders)
PROCESSING_QUEUE = "copy:processing"
RESULT_QUEUE = "copy:results"
PRICE_MONITOR_QUEUE = "price_monitor:pending"  # deferred market-open tasks

HEARTBEAT_INTERVAL_S = 5
HEARTBEAT_TTL_S = 15
WORK_LOOP_BACKOFF_S = 1
BRPOP_TIMEOUT_S = 5


def heartbeat_key(worker_id: str) -> str:
    return f"worker:{worker_id}:heartbeat"


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


class Worker:
    """Long-running CopyTrade worker."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.worker_id = self.settings.worker_id
        self.concurrency = self.settings.worker_concurrency
        self.running = False

        # Resources are created in start(); declared here for type hints.
        self.redis: Any = None
        self.exchange_pool: ExchangeClientPool | None = None
        self.executor: TaskExecutor | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Wire resources and run the heartbeat + work loops forever."""
        log.info(
            "worker_starting",
            worker_id=self.worker_id,
            concurrency=self.concurrency,
        )

        configure_default_limiter(
            window_s=self.settings.hl_rate_limit_window,
            max_weight=self.settings.hl_rate_limit_max_weight,
            max_retries=self.settings.hl_rate_limit_max_retries,
            retry_base_delay=self.settings.hl_rate_limit_retry_base_delay,
        )
        log.info(
            "hl_rate_limiter_configured",
            window_s=self.settings.hl_rate_limit_window,
            max_weight=self.settings.hl_rate_limit_max_weight,
        )

        self.redis = create_redis(self.settings.redis_url)
        await ping_redis(self.redis)

        self.exchange_pool = ExchangeClientPool()
        self.executor = TaskExecutor(
            exchange_pool=self.exchange_pool,
            encryption_key=self.settings.encryption_key,
            slippage_bps=self.settings.slippage_bps,
            is_mainnet=self.settings.hyperliquid_network == "mainnet",
            price_monitor_max_deviation_bps=self.settings.price_monitor_max_deviation_bps,
        )

        self.running = True
        try:
            await asyncio.gather(
                self._heartbeat_loop(),
                self._work_loop(),
            )
        finally:
            self.running = False

    async def stop(self) -> None:
        """Tear down resources. Safe to call from a signal handler."""
        log.info("worker_stopping", worker_id=self.worker_id)
        self.running = False
        if self.exchange_pool is not None:
            await self.exchange_pool.close_all()
        if self.redis is not None:
            await self.redis.aclose()

    # ------------------------------------------------------------------
    # Heartbeat
    # ------------------------------------------------------------------

    async def _heartbeat_loop(self) -> None:
        """Refresh the heartbeat key every ``HEARTBEAT_INTERVAL_S`` seconds."""
        key = heartbeat_key(self.worker_id)
        while self.running:
            try:
                await self.redis.set(key, str(int(time.time())), ex=HEARTBEAT_TTL_S)
            except Exception as exc:  # noqa: BLE001 — keep the loop alive
                log.error("heartbeat_error", error=str(exc))
            await asyncio.sleep(HEARTBEAT_INTERVAL_S)

    async def _heartbeat_once(self) -> None:
        """Send exactly one heartbeat — convenient for tests."""
        await self.redis.set(
            heartbeat_key(self.worker_id),
            str(int(time.time())),
            ex=HEARTBEAT_TTL_S,
        )

    # ------------------------------------------------------------------
    # Work loop
    # ------------------------------------------------------------------

    async def _work_loop(self) -> None:
        """Pull batches, execute them concurrently, push results."""
        while self.running:
            try:
                tasks = await self._fetch_tasks(self.concurrency)

                if not tasks:
                    task = await self._wait_for_task(timeout=BRPOP_TIMEOUT_S)
                    if task is not None:
                        tasks = [task]
                    else:
                        continue

                log.info(
                    "batch_start",
                    count=len(tasks),
                    worker=self.worker_id,
                )
                raw_results = await asyncio.gather(
                    *[self._process_one(t) for t in tasks],
                    return_exceptions=True,
                )

                valid: list[CopyResult] = []
                price_pending: list[CopyTask] = []
                for task, r in zip(tasks, raw_results):
                    if isinstance(r, CopyResult):
                        valid.append(r)
                        if r.status == "price_pending":
                            price_pending.append(task)
                    elif isinstance(r, Exception):
                        log.error("task_exception", error=str(r))

                if valid:
                    await self._push_results(valid)
                if price_pending:
                    await self._push_price_pending(price_pending)

                log.info(
                    "batch_done",
                    count=len(valid),
                    price_pending=len(price_pending),
                    worker=self.worker_id,
                )

            except Exception as exc:  # noqa: BLE001 — never let the loop die
                log.error("work_loop_error", error=str(exc))
                await asyncio.sleep(WORK_LOOP_BACKOFF_S)

    # ------------------------------------------------------------------
    # Queue helpers
    # ------------------------------------------------------------------

    async def _fetch_tasks(self, max_count: int) -> list[CopyTask]:
        """Drain up to ``max_count`` tasks (urgent queue first), non-blocking."""
        tasks: list[CopyTask] = []

        for _ in range(max_count):
            raw = await self.redis.rpop(URGENT_QUEUE)
            if raw is None:
                break
            tasks.append(task_from_bytes(raw))

        remaining = max_count - len(tasks)
        for _ in range(remaining):
            raw = await self.redis.rpop(TASK_QUEUE)
            if raw is None:
                break
            tasks.append(task_from_bytes(raw))

        return tasks

    async def _wait_for_task(self, timeout: int) -> CopyTask | None:
        """Block on BRPOP across both queues with ``timeout`` seconds."""
        result = await self.redis.brpop([URGENT_QUEUE, TASK_QUEUE], timeout=timeout)
        if result is None:
            return None
        _queue_name, raw = result
        return task_from_bytes(raw)

    async def _process_one(self, task: CopyTask) -> CopyResult:
        """Execute one task. Always returns a :class:`CopyResult`."""
        assert self.executor is not None  # set in start()
        return await self.executor.execute(task)

    async def _push_results(self, results: list[CopyResult]) -> None:
        """LPUSH every result in a single Redis pipeline."""
        pipe = self.redis.pipeline()
        for r in results:
            pipe.lpush(RESULT_QUEUE, result_to_bytes(r))
        await pipe.execute()

    async def _push_price_pending(self, tasks: list[CopyTask]) -> None:
        """Forward price-deviated tasks to the coordinator price monitor."""
        pipe = self.redis.pipeline()
        for t in tasks:
            pipe.lpush(PRICE_MONITOR_QUEUE, task_to_bytes(t))
        await pipe.execute()
        log.info(
            "price_pending_forwarded",
            count=len(tasks),
            worker=self.worker_id,
        )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


async def main() -> None:
    worker = Worker()
    try:
        await worker.start()
    except KeyboardInterrupt:
        pass
    finally:
        await worker.stop()


if __name__ == "__main__":
    import uvloop

    uvloop.install()
    asyncio.run(main())
