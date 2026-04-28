"""CopyTrade coordinator entry point.

The coordinator wires together every background component:

* One :class:`MasterListener` per active master (websocket → fan-out).
* :class:`TaskGenerator` / :class:`NonceManager` for the fan-out.
* :class:`ResultConsumer` for draining worker results into PostgreSQL.
* :class:`CacheSync` for the Redis follower/meta caches.
* :class:`BalancePoller` for periodic balance + leverage refresh.
* :class:`WebhookSender` for per-box event fan-out.

A shared :class:`asyncio.Event` (``copy_event``) couples the balance
poller to the hot copy path — the poller waits on it before each batch
so it never contends with live order fan-out.

``start()`` is infinite; tests should drive the coordinator through
``_init_components``, ``_load_masters_and_boxes``, ``_on_master_fill``
and ``stop`` directly instead.
"""

from __future__ import annotations

import asyncio
import os
import time as _time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from src.common.config import Settings, get_settings
from src.common.database import create_engine, create_session_factory
from src.common.exchange import ExchangeClientPool
from src.common.hl_client import HyperliquidClient
from src.common.rate_limiter import configure_default_limiter
from src.common.models import Box, Master, MasterOrder, MasterTrade, TerminalDesync
from src.common.redis import create_redis, ping_redis
from src.common.schemas import HyperliquidFill
from src.coordinator.balance_poller import BalancePoller
from src.coordinator.cache_sync import CacheSync
from src.coordinator.fill_enricher import FillEnricher
from src.coordinator.fill_watcher import FillWatcher
from src.coordinator.master_listener import Action, MasterListener
from src.coordinator.nonce_manager import NonceManager
from src.coordinator.price_monitor import PriceMonitorService
from src.coordinator.reconciliation import ReconciliationService
from src.coordinator.result_consumer import ResultConsumer
from src.coordinator.task_generator import TaskGenerator
from src.coordinator.webhook_sender import WebhookSender

log = structlog.get_logger(__name__)

_TRADE_ID_KEY = "master_trade:{master_id}:{coin}:{side}"
_TRADE_ID_TTL = 60 * 60 * 24 * 7  # 7 days


def _fill_trade_side(direction: str) -> str:
    """Map fill direction to trade side ('long' or 'short')."""
    return "long" if "Long" in direction else "short"


async def _get_or_create_trade(
    session: Any,
    redis: Any,
    master_id: int,
    coin: str,
    trade_side: str,
) -> int | None:
    """Return trade_id for (master_id, coin, trade_side), creating if needed.

    Result is cached in Redis so subsequent fills for the same trade skip
    the DB lookup entirely.
    """
    redis_key = _TRADE_ID_KEY.format(
        master_id=master_id, coin=coin, side=trade_side
    )
    cached = await redis.get(redis_key)
    if cached:
        raw = cached.decode() if isinstance(cached, bytes) else cached
        return int(raw)

    stmt = select(MasterTrade).where(
        MasterTrade.master_id == master_id,
        MasterTrade.coin == coin,
        MasterTrade.side == trade_side,
        MasterTrade.status == "active",
    )
    row = (await session.execute(stmt)).scalar_one_or_none()

    if row is None:
        row = MasterTrade(
            master_id=master_id,
            coin=coin,
            side=trade_side,
            status="active",
        )
        session.add(row)
        try:
            await session.flush()
        except Exception:
            await session.rollback()
            # Race: another path inserted first — re-read
            row = (await session.execute(stmt)).scalar_one_or_none()
            if row is None:
                return None

    trade_id: int = row.id
    await redis.setex(redis_key, _TRADE_ID_TTL, str(trade_id))
    return trade_id


class Coordinator:
    """Top-level orchestrator for every coordinator-side subsystem."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.running = False
        self.copy_event: asyncio.Event = asyncio.Event()
        self.copy_event.set()  # initial state: balance poller is free to run

        # Resources — populated by _init_components(), left as None until then.
        self.redis: Any = None
        self.engine: AsyncEngine | None = None
        self.session_factory: async_sessionmaker | None = None
        self.hl_client: HyperliquidClient | None = None
        self.exchange_pool: ExchangeClientPool | None = None

        # Components
        self.nonce_manager: NonceManager | None = None
        self.task_generator: TaskGenerator | None = None
        self.result_consumer: ResultConsumer | None = None
        self.fill_enricher: FillEnricher | None = None
        self.cache_sync: CacheSync | None = None
        self.balance_poller: BalancePoller | None = None
        self.webhook_sender: WebhookSender | None = None
        self.price_monitor: PriceMonitorService | None = None
        self.fill_watcher: FillWatcher | None = None
        self.reconciliation: ReconciliationService | None = None

        # Per-master websocket listeners
        self._listeners: dict[int, MasterListener] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _init_components(self) -> None:
        """Create every resource + component. Safe to call from tests."""
        log.info("coordinator_init")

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
        log.info("redis_connected")

        self.engine = create_engine(self.settings.database_url)
        self.session_factory = create_session_factory(self.engine)
        log.info("database_connected")

        # hl_client is used by MasterListener + CacheSync (always HL).
        self.hl_client = HyperliquidClient(self.settings.hl_base_url)
        log.info("hl_client_created")

        # exchange_pool is used by BalancePoller + ResultConsumer + workers
        # (platform-agnostic paths that dispatch per terminal.platform).
        self.exchange_pool = ExchangeClientPool()
        log.info("exchange_pool_created")

        self.nonce_manager = NonceManager(self.redis)
        self.task_generator = TaskGenerator(
            self.redis,
            self.nonce_manager,
            session_factory=self.session_factory,
        )
        self.result_consumer = ResultConsumer(
            self.redis,
            self.session_factory,
            exchange_pool=self.exchange_pool,
            batch_size=self.settings.result_batch_size,
        )
        self.fill_enricher = FillEnricher(
            self.redis,
            self.session_factory,
            self.exchange_pool,
            encryption_key=self.settings.encryption_key,
        )
        self.cache_sync = CacheSync(
            self.redis,
            self.session_factory,
            self.hl_client,
            sync_interval=self.settings.cache_sync_interval,
        )
        self.balance_poller = BalancePoller(
            self.redis,
            self.session_factory,
            self.exchange_pool,
            poll_interval=self.settings.balance_poll_interval,
            copy_event=self.copy_event,
            encryption_key=self.settings.encryption_key,
        )
        self.webhook_sender = WebhookSender()
        self.fill_watcher = FillWatcher(
            redis=self.redis,
            session_factory=self.session_factory,
            exchange_pool=self.exchange_pool,
            nonce_manager=self.nonce_manager,
        )
        self.price_monitor = PriceMonitorService(
            redis=self.redis,
            hl_client=self.hl_client,
            nonce_manager=self.nonce_manager,
            window=self.settings.price_monitor_window,
            check_interval=self.settings.price_monitor_check_interval,
            max_deviation_bps=self.settings.price_monitor_max_deviation_bps,
        )

        shard_index = int(os.environ.get("COORDINATOR_SHARD_INDEX", "0"))
        total_shards = int(os.environ.get("COORDINATOR_TOTAL_SHARDS", "1"))

        self.reconciliation = ReconciliationService(
            redis=self.redis,
            session_factory=self.session_factory,
            exchange_pool=self.exchange_pool,
            interval_s=self.settings.reconciliation_interval,
            shard_index=shard_index,
            total_shards=total_shards,
        )

    async def start(self) -> None:
        """Initialize + run every component until cancelled / first error."""
        await self._init_components()
        await self._load_masters_and_boxes()

        assert self.cache_sync is not None  # for type checkers
        await self.cache_sync.sync_all()
        log.info("initial_cache_sync_done")

        self.running = True
        tasks: list[asyncio.Task] = [
            asyncio.create_task(self.cache_sync.start(), name="cache_sync"),
            asyncio.create_task(
                self.result_consumer.start(), name="result_consumer"  # type: ignore[union-attr]
            ),
            asyncio.create_task(
                self.fill_enricher.start(), name="fill_enricher"  # type: ignore[union-attr]
            ),
            asyncio.create_task(
                self.balance_poller.start(), name="balance_poller"  # type: ignore[union-attr]
            ),
            asyncio.create_task(
                self.webhook_sender.start(), name="webhook_sender"  # type: ignore[union-attr]
            ),
            asyncio.create_task(
                self.price_monitor.start(), name="price_monitor"  # type: ignore[union-attr]
            ),
            asyncio.create_task(
                self.fill_watcher.start(), name="fill_watcher"  # type: ignore[union-attr]
            ),
            asyncio.create_task(
                self.reconciliation.start(), name="reconciliation"  # type: ignore[union-attr]
            ),
        ]
        for master_id, listener in self._listeners.items():
            tasks.append(
                asyncio.create_task(
                    listener.start(), name=f"listener_{master_id}"
                )
            )

        log.info(
            "coordinator_started",
            listeners=len(self._listeners),
            tasks=len(tasks),
        )

        try:
            done, _pending = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_EXCEPTION
            )
            for task in done:
                if task.exception() is not None:
                    log.error(
                        "task_failed",
                        task=task.get_name(),
                        error=str(task.exception()),
                    )
        except asyncio.CancelledError:
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def stop(self) -> None:
        """Tear down whichever components were started. Safe to call anytime."""
        log.info("coordinator_stopping")
        self.running = False

        for listener in self._listeners.values():
            try:
                await listener.stop()
            except Exception as exc:  # noqa: BLE001 — best-effort shutdown
                log.error("listener_stop_error", error=str(exc))

        if self.cache_sync is not None:
            await self.cache_sync.stop()
        if self.result_consumer is not None:
            await self.result_consumer.stop()
        if self.balance_poller is not None:
            await self.balance_poller.stop()
        if self.webhook_sender is not None:
            await self.webhook_sender.stop()
        if self.price_monitor is not None:
            await self.price_monitor.stop()
        if self.fill_watcher is not None:
            await self.fill_watcher.stop()
        if self.reconciliation is not None:
            await self.reconciliation.stop()
        if self.fill_enricher is not None:
            await self.fill_enricher.stop()
        if self.exchange_pool is not None:
            await self.exchange_pool.close_all()
        if self.hl_client is not None:
            await self.hl_client.close()
        if self.redis is not None:
            await self.redis.aclose()
        if self.engine is not None:
            await self.engine.dispose()

        log.info("coordinator_stopped")

    # ------------------------------------------------------------------
    # Bootstrap from DB
    # ------------------------------------------------------------------

    async def _load_masters_and_boxes(self) -> None:
        """Build a listener per active master and register every active box."""
        assert self.session_factory is not None
        assert self.task_generator is not None
        assert self.hl_client is not None
        assert self.webhook_sender is not None

        async with self.session_factory() as session:
            master_rows = await session.execute(
                select(Master).where(Master.status == "active")
            )
            masters = list(master_rows.scalars().all())

            for master in masters:
                master_id = master.id

                async def _on_order(
                    action: Action,
                    order_info: dict,
                    _mid: int = master_id,
                ) -> None:
                    await self._on_master_order(_mid, action, order_info)

                listener = MasterListener(
                    ws_url=self.settings.hl_ws_url,
                    master_id=master_id,
                    wallet_address=master.wallet_address,
                    task_generator=self.task_generator,
                    hl_client=self.hl_client,
                    redis=self.redis,
                    on_fill_callback=self._on_master_fill,
                    on_order_callback=_on_order,
                )
                self._listeners[master_id] = listener
            log.info("masters_loaded", count=len(masters))

            box_rows = await session.execute(
                select(Box).where(Box.status == "active")
            )
            boxes = list(box_rows.scalars().all())
            for box in boxes:
                self.webhook_sender.register_box(box.id, box.url, box.token)
            log.info("boxes_loaded", count=len(boxes))

    # ------------------------------------------------------------------
    # Fill persistence (on_fill_callback for MasterListener)
    # ------------------------------------------------------------------

    async def _on_master_fill(
        self,
        master_id: int,
        fill: HyperliquidFill,
        leverage: int,
    ) -> int | None:
        """Insert a ``master_orders`` row and return its id.

        Duplicate tid (same master + same trade) is a benign race — the
        existing row's id is returned instead.
        """
        assert self.session_factory is not None

        order_type = "market"
        if self.redis and fill.oid:
            tpsl_raw = await self.redis.get(f"tpsl_oid:{master_id}:{fill.oid}")
            if tpsl_raw:
                order_type = tpsl_raw.decode() if isinstance(tpsl_raw, bytes) else str(tpsl_raw)
            elif not fill.crossed:
                order_type = "limit"

        trade_side = _fill_trade_side(fill.dir)

        # When a close fill empties the master position, proactively resolve all
        # terminal desyncs for that (coin, position_side). The position in Redis
        # has already been updated by apply_fill() before this callback fires.
        if fill.dir.startswith("Close") and self.redis:
            pos_field = f"{fill.coin}:{'B' if trade_side == 'long' else 'S'}"
            try:
                remaining = await self.redis.hget(
                    f"master:{master_id}:positions", pos_field
                )
                if remaining is None:
                    asyncio.create_task(
                        self._resolve_desyncs_on_close(master_id, fill.coin, trade_side),
                        name=f"resolve_desyncs_{master_id}_{fill.coin}_{trade_side}",
                    )
            except Exception as exc:
                log.error("desync_close_check_error", master_id=master_id, error=str(exc))

        async with self.session_factory() as session:
            try:
                trade_id = await _get_or_create_trade(
                    session, self.redis, master_id, fill.coin, trade_side
                )

                # If a pending limit-placement row exists (tid = -oid), update it
                # with real fill data instead of inserting a duplicate.
                if fill.oid:
                    q = await session.execute(
                        select(MasterOrder).where(
                            MasterOrder.master_id == master_id,
                            MasterOrder.oid == fill.oid,
                            MasterOrder.tid < 0,
                        )
                    )
                    placement = q.scalar_one_or_none()
                    if placement is not None:
                        placement.tid = fill.tid
                        placement.price = Decimal(fill.px)
                        placement.size = Decimal(fill.sz)
                        placement.direction = fill.dir
                        placement.start_position = Decimal(fill.start_position)
                        placement.closed_pnl = Decimal(fill.closed_pnl)
                        placement.fee = Decimal(fill.fee)
                        placement.fee_token = fill.fee_token
                        placement.hash = fill.hash
                        placement.hl_time = fill.time
                        placement.crossed = fill.crossed
                        placement.order_type = order_type
                        placement.leverage = leverage
                        placement.trade_id = trade_id
                        await session.commit()
                        await session.refresh(placement)
                        log.info(
                            "limit_placement_updated_on_fill",
                            master_id=master_id,
                            order_id=placement.id,
                            coin=fill.coin,
                            direction=fill.dir,
                        )
                        return placement.id

                order = MasterOrder(
                    master_id=master_id,
                    tid=fill.tid,
                    oid=fill.oid,
                    coin=fill.coin,
                    side=fill.side,
                    direction=fill.dir,
                    size=Decimal(fill.sz),
                    price=Decimal(fill.px),
                    leverage=leverage,
                    start_position=Decimal(fill.start_position),
                    closed_pnl=Decimal(fill.closed_pnl),
                    fee=Decimal(fill.fee),
                    fee_token=fill.fee_token,
                    hash=fill.hash,
                    hl_time=fill.time,
                    crossed=fill.crossed,
                    order_type=order_type,
                    trade_id=trade_id,
                )
                session.add(order)
                await session.commit()
                await session.refresh(order)
                log.info(
                    "master_order_saved",
                    master_id=master_id,
                    order_id=order.id,
                    coin=fill.coin,
                    direction=fill.dir,
                )
                return order.id
            except IntegrityError:
                await session.rollback()
                log.warning(
                    "master_order_duplicate",
                    master_id=master_id,
                    tid=fill.tid,
                )
                existing = await session.execute(
                    select(MasterOrder).where(
                        MasterOrder.master_id == master_id,
                        MasterOrder.tid == fill.tid,
                    )
                )
                row = existing.scalar_one_or_none()
                return row.id if row is not None else None
            except Exception as exc:  # noqa: BLE001 — fall back, do not raise
                await session.rollback()
                log.error("master_order_save_error", error=str(exc))
                return None

    async def _resolve_desyncs_on_close(
        self,
        master_id: int,
        coin: str,
        position_side: str,
    ) -> None:
        """Resolve all active desyncs for (master_id, coin, position_side) when the master fully closes the position.

        Runs as a background task so it never blocks the critical fill path.
        DB records are marked auto-resolved; Redis display keys are deleted so
        the reconciliation service starts fresh on its next cycle.
        """
        assert self.session_factory is not None
        assert self.redis is not None

        async with self.session_factory() as session:
            try:
                result = await session.execute(
                    update(TerminalDesync)
                    .where(
                        TerminalDesync.master_id == master_id,
                        TerminalDesync.coin == coin,
                        TerminalDesync.position_side == position_side,
                        TerminalDesync.resolved_at.is_(None),
                    )
                    .values(
                        resolved_at=datetime.now(timezone.utc),
                        auto_resolved=True,
                    )
                )
                await session.commit()
                if result.rowcount:
                    log.info(
                        "desyncs_resolved_on_trade_close",
                        master_id=master_id,
                        coin=coin,
                        position_side=position_side,
                        count=result.rowcount,
                    )
            except Exception as exc:
                await session.rollback()
                log.error(
                    "desync_resolve_on_close_db_error",
                    master_id=master_id,
                    coin=coin,
                    position_side=position_side,
                    error=str(exc),
                )
                return  # don't clear Redis if DB write failed

        # Delete Redis display keys for all followers so the monitor is clean.
        # Reconciliation will re-detect and rebuild any remaining desyncs on
        # other coins/sides within its next cycle.
        try:
            raw_followers = await self.redis.hgetall(f"followers:master:{master_id}")
            if raw_followers:
                pipe = self.redis.pipeline()
                for tid_b in raw_followers.keys():
                    try:
                        tid = int(
                            tid_b.decode() if isinstance(tid_b, (bytes, bytearray)) else tid_b
                        )
                    except (ValueError, AttributeError):
                        continue
                    pipe.delete(
                        f"desync:{tid}:{master_id}",
                        f"desync:{tid}:{master_id}:ts",
                        f"desync_streak:{tid}:{master_id}",
                    )
                await pipe.execute()
        except Exception as exc:
            log.error(
                "desync_resolve_on_close_redis_error",
                master_id=master_id,
                coin=coin,
                position_side=position_side,
                error=str(exc),
            )

    async def _on_master_order(
        self,
        master_id: int,
        action: Action,
        order_info: dict,
    ) -> None:
        """Fan out a limit/trigger order or cancel to all followers."""
        assert self.task_generator is not None

        if action == Action.PLACE_ORDER:
            count = await self.task_generator.generate_order(master_id, order_info)
            log.info(
                "order_fanned_out",
                master_id=master_id,
                oid=order_info.get("oid"),
                order_type=order_info.get("order_type"),
                count=count,
            )
            if order_info.get("order_type") == "limit" and self.session_factory is not None:
                await self._persist_limit_placement(master_id, order_info)
        elif action == Action.CANCEL_ORDER:
            count = await self.task_generator.generate_cancel(master_id, order_info)
            log.info(
                "cancel_fanned_out",
                master_id=master_id,
                oid=order_info.get("oid"),
                count=count,
            )
            if self.session_factory is not None:
                await self._mark_order_cancelled(master_id, order_info)

    async def _persist_limit_placement(self, master_id: int, order_info: dict) -> None:
        """Create a pending master_orders row when a limit order is placed.

        Uses tid = -oid as a placeholder so the row is identifiable and
        does not conflict with real fill tids (always positive). When the
        order fills, _on_master_fill finds this row by oid and updates it.
        """
        assert self.session_factory is not None
        oid = order_info["oid"]
        side = order_info["side"]
        reduce_only = order_info.get("reduce_only", False)
        direction = (
            ("Close Short" if reduce_only else "Open Long")
            if side == "B"
            else ("Close Long" if reduce_only else "Open Short")
        )
        trade_side = _fill_trade_side(direction)
        async with self.session_factory() as session:
            try:
                trade_id = await _get_or_create_trade(
                    session, self.redis, master_id, order_info["coin"], trade_side
                )
                order = MasterOrder(
                    master_id=master_id,
                    tid=-oid,
                    oid=oid,
                    coin=order_info["coin"],
                    side=side,
                    direction=direction,
                    size=Decimal(str(order_info.get("size") or "0")),
                    price=Decimal(str(order_info.get("limit_px") or "0")),
                    leverage=int(order_info.get("leverage") or 1),
                    start_position=Decimal(str(order_info.get("master_position_size") or "0")),
                    hl_time=int(_time.time() * 1000),
                    crossed=order_info.get("is_cross", True),
                    order_type="limit",
                    trade_id=trade_id,
                )
                session.add(order)
                await session.commit()
                log.info(
                    "limit_placement_saved",
                    master_id=master_id,
                    oid=oid,
                    coin=order_info["coin"],
                    direction=direction,
                )
            except IntegrityError:
                await session.rollback()
                log.warning("limit_placement_duplicate", master_id=master_id, oid=oid)
            except Exception as exc:
                await session.rollback()
                log.error("limit_placement_save_error", master_id=master_id, error=str(exc))

    async def _mark_order_cancelled(self, master_id: int, order_info: dict) -> None:
        """Mark a pending limit MasterOrder row as cancelled.

        Finds the placeholder row (tid = -oid) written by _persist_limit_placement
        and sets order_type = "cancelled" so the trades feed reflects the cancellation.
        Does nothing when the order had already filled (no placeholder row exists).
        """
        assert self.session_factory is not None
        oid = order_info.get("oid")
        if not oid:
            return
        async with self.session_factory() as session:
            try:
                q = await session.execute(
                    select(MasterOrder).where(
                        MasterOrder.master_id == master_id,
                        MasterOrder.oid == oid,
                        MasterOrder.tid < 0,
                    )
                )
                row = q.scalar_one_or_none()
                if row is None:
                    return  # already filled — no pending row to update
                row.order_type = "cancelled"
                await session.commit()
                log.info(
                    "limit_order_marked_cancelled",
                    master_id=master_id,
                    oid=oid,
                    coin=order_info.get("coin"),
                )
            except Exception as exc:
                await session.rollback()
                log.error("mark_cancelled_error", master_id=master_id, oid=oid, error=str(exc))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


async def main() -> None:
    coordinator = Coordinator()
    try:
        await coordinator.start()
    except KeyboardInterrupt:
        pass
    finally:
        await coordinator.stop()


if __name__ == "__main__":
    import uvloop

    uvloop.install()
    asyncio.run(main())
