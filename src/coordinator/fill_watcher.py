"""Watch 'placed' limit-copy TerminalOrders and reconcile with exchange state.

Each tick this service:
  1. Loads all TerminalOrder rows with status='placed' that are older than
     MIN_ORDER_AGE_S seconds (so freshly placed orders are not touched).
  2. Groups them by terminal and fetches open orders from the exchange once
     per terminal (one network call per terminal per tick).
  3. For each order:
     - Gone from exchange → check fills:
         fill found  → update status="filled", queue FillEnrich task
         no fill     → update status="expired" (cancelled externally)
     - Still on exchange + age >= FILL_TIMEOUT_S → timeout:
         follower already has position → cancel limit, mark "expired"
         master has position, follower lacks it → cancel + market fallback,
           mark "forced_market"
         neither → cancel limit, mark "expired"
     - Still on exchange + age < FILL_TIMEOUT_S → skip (order still pending)

A Redis lock (fill_watcher:lock:{order_id}) with LOCK_TTL_S expiry prevents
double-processing across overlapping ticks and across multiple coordinator
instances.

Partial fills: when an order disappears from the book with fill_sz < size,
the remaining amount is sent as a new market fallback task.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from typing import Any, NamedTuple

import orjson
import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.common.exchange.pool import ExchangeClientPool
from src.common.models import MasterOrder, Terminal, TerminalDesync, TerminalOrder
from src.common.schemas import (
    CopyTask,
    FillEnrichTask,
    enrich_task_to_bytes,
    task_to_bytes,
)
from src.coordinator.nonce_manager import NonceManager

log = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Redis keys (mirrored from task_generator / master_listener)
# ---------------------------------------------------------------------------

_URGENT_QUEUE = "copy:tasks:urgent"
_TASK_QUEUE = "copy:tasks"
_FILL_ENRICH_QUEUE = "copy:fills:pending"
_MIDS_KEY = "prices:mids"
_META_PREFIX = "meta:"
_FOLLOWERS_PREFIX = "followers:master:"
_POSITIONS_KEY = "master:{master_id}:positions"
_ORDER_MAP_KEY = "master:{master_id}:order_map:{master_oid}"
_ORDER_META_KEY = "master:{master_id}:order_meta:{master_oid}"
_REV_ORDER_MAP_KEY = "master:{master_id}:rev_order_map:{terminal_id}"
_ORDER_MAP_TTL = 60 * 60 * 24 * 7

# ---------------------------------------------------------------------------
# PATCH: Redis desync keys (mirrored from reconciliation.py)
# ---------------------------------------------------------------------------
_DESYNC_REDIS_KEY = "desync:{terminal_id}:{master_id}"
_DESYNC_TS_KEY = "desync:{terminal_id}:{master_id}:ts"
_DESYNC_REDIS_TTL = 3600  # 1 h

# ---------------------------------------------------------------------------
# Tuning constants
# ---------------------------------------------------------------------------

import os as _os


def _env_float(name: str, default: float) -> float:
    raw = _os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = _os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


POLL_INTERVAL_S = _env_float("FILL_WATCHER_POLL_INTERVAL", 15.0)
MIN_ORDER_AGE_S = _env_int("FILL_WATCHER_MIN_ORDER_AGE", 15)        # don't touch orders younger than this
FILL_TIMEOUT_S = _env_int("FILL_WATCHER_FILL_TIMEOUT", 60)          # order age after which we cancel + market fallback
LOCK_TTL_S = _env_int("FILL_WATCHER_LOCK_TTL", 120)                 # Redis lock TTL — prevents double-processing
MAX_ORDERS_PER_TICK = _env_int("FILL_WATCHER_MAX_ORDERS_PER_TICK", 500)  # max rows loaded from DB per tick
CONCURRENT_TERMINALS = _env_int("FILL_WATCHER_CONCURRENT_TERMINALS", 12)  # concurrent exchange API calls

_FILL_ENRICH_DELAY_MS = 2_000  # initial delay before FillEnricher checks


# Mirror from reconciliation.py — import directly in production code.
_DESYNC_TIER_SLOT_KEY = "desync_tier:{tier}:{terminal_id}:{master_id}"
_TIER_SLOT_TTL_MEDIUM = 180   # MEDIUM_INTERVAL_S * 4 = 45 * 4
_TIER_SLOT_TTL_FAST = 4500    # FAST_FULL_SWEEP_INTERVAL_S * _FAST_SHARD_N * 3 = 300*5*3
_MEDIUM_TIER_IDX = 1          # 0=fast, 1=medium, 2=slow
_LUA_TIER_MERGE = """
local f = redis.call('GET', KEYS[1])
local m = redis.call('GET', KEYS[2])
local s = redis.call('GET', KEYS[3])
local idx = tonumber(ARGV[3]) + 1
local cur
if idx == 1 then cur = f elseif idx == 2 then cur = m else cur = s end
if cur == ARGV[1] then
    redis.call('EXPIRE', KEYS[idx], tonumber(ARGV[2]))
else
    redis.call('SET', KEYS[idx], ARGV[1], 'EX', tonumber(ARGV[2]))
end
return {f, m, s}
"""


# ---------------------------------------------------------------------------
# Data carrier (avoids re-querying inside helpers)
# ---------------------------------------------------------------------------


class PlacedOrder(NamedTuple):
    """Flattened row from the DB query (TerminalOrder + Terminal join)."""

    id: int
    terminal_id: int
    hl_order_id: int
    coin: str
    side: str
    direction: str
    size: Decimal | None
    master_price: Decimal | None
    leverage: int | None
    created_at: datetime
    master_order_id: int | None   # DB PK of MasterOrder
    master_exchange_oid: int | None  # exchange OID of master's limit order
    trade_id: int | None
    # From Terminal join
    master_id: int
    wallet_address: str
    agent_address: str
    agent_key_encrypted: str
    amount: Decimal
    ratio: int
    balance: Decimal
    margin_used: Decimal
    platform: str
    platform_config: dict | None


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class FillWatcher:
    """Background service: monitor resting limit-copy orders for drift."""

    def __init__(
        self,
        redis: Any,
        session_factory: async_sessionmaker,
        exchange_pool: ExchangeClientPool,
        nonce_manager: NonceManager,
        shard_index: int = 0,
        total_shards: int = 1,
    ) -> None:
        self.redis = redis
        self.session_factory = session_factory
        self.exchange_pool = exchange_pool
        self.nonce_manager = nonce_manager
        self.shard_index = shard_index
        self.total_shards = total_shards
        self.running = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self.running = True
        log.info(
            "fill_watcher_starting",
            timeout_s=FILL_TIMEOUT_S,
            shard_index=self.shard_index,
            total_shards=self.total_shards,
        )
        while self.running:
            try:
                await self._tick()
            except Exception as exc:
                log.error("fill_watcher_tick_error", error=str(exc))
            await asyncio.sleep(POLL_INTERVAL_S)

    async def stop(self) -> None:
        self.running = False

    def _owns(self, master_id: int) -> bool:
        return (master_id % self.total_shards) == self.shard_index

    # ------------------------------------------------------------------
    # Main tick
    # ------------------------------------------------------------------

    async def _tick(self) -> None:
        orders = await self._load_placed_orders()
        if not orders:
            return

        by_terminal: dict[int, list[PlacedOrder]] = {}
        for order in orders:
            by_terminal.setdefault(order.terminal_id, []).append(order)

        log.info(
            "fill_watcher_tick",
            placed_orders=len(orders),
            terminals=len(by_terminal),
        )

        semaphore = asyncio.Semaphore(CONCURRENT_TERMINALS)
        results = await asyncio.gather(
            *[
                self._process_terminal(tid, t_orders, semaphore)
                for tid, t_orders in by_terminal.items()
            ],
            return_exceptions=True,
        )
        for exc in results:
            if isinstance(exc, Exception):
                log.error("fill_watcher_terminal_error", error=str(exc))

    # ------------------------------------------------------------------
    # Terminal-level processing
    # ------------------------------------------------------------------

    async def _process_terminal(
        self,
        terminal_id: int,
        orders: list[PlacedOrder],
        semaphore: asyncio.Semaphore,
    ) -> None:
        async with semaphore:
            first = orders[0]
            client = self.exchange_pool.get(
                first.platform, first.platform_config or {}
            )
            try:
                exchange_orders = await client.get_open_orders(first.wallet_address)
                open_oids: set[int] = {o["oid"] for o in exchange_orders}
            except Exception as exc:
                log.warning(
                    "fill_watcher_open_orders_error",
                    terminal_id=terminal_id,
                    wallet=first.wallet_address,
                    error=str(exc),
                )
                return

            now_ts = time.time()
            for order in orders:
                try:
                    await self._process_order(order, open_oids, now_ts)
                except Exception as exc:
                    log.error(
                        "fill_watcher_order_error",
                        terminal_order_id=order.id,
                        error=str(exc),
                    )

    # ------------------------------------------------------------------
    # Per-order routing
    # ------------------------------------------------------------------

    async def _process_order(
        self,
        order: PlacedOrder,
        open_oids: set[int],
        now_ts: float,
    ) -> None:
        lock_key = f"fill_watcher:lock:{order.id}"
        acquired = await self.redis.set(lock_key, "1", nx=True, ex=LOCK_TTL_S)
        if not acquired:
            return  # another tick is already handling this order

        age_s = now_ts - order.created_at.timestamp()

        try:
            if order.hl_order_id not in open_oids:
                await self._handle_gone(order)
            elif age_s >= FILL_TIMEOUT_S:
                await self._handle_timeout(order)
            else:
                # Order is resting and still within timeout — check again next tick
                await self.redis.delete(lock_key)
        except Exception:
            # Release lock so the next tick can retry
            await self.redis.delete(lock_key)
            raise

    # ------------------------------------------------------------------
    # Case 1: order gone from exchange (filled or cancelled)
    # ------------------------------------------------------------------

    async def _handle_gone(self, order: PlacedOrder) -> None:
        start_ms = int(order.created_at.timestamp() * 1000)
        client = self.exchange_pool.get(order.platform, order.platform_config or {})
        try:
            fills = await client.get_user_fills_by_time(
                order.wallet_address, start_ms
            )
        except Exception as exc:
            log.warning(
                "fill_watcher_fills_fetch_error",
                terminal_order_id=order.id,
                wallet=order.wallet_address,
                error=str(exc),
            )
            # Release lock so the next tick retries
            await self.redis.delete(f"fill_watcher:lock:{order.id}")
            return

        fill = next(
            (f for f in fills if f.get("oid") == order.hl_order_id),
            None,
        )

        if fill:
            filled_sz = Decimal(str(fill.get("sz", "0")))
            original_sz = order.size or Decimal("0")
            remaining = original_sz - filled_sz

            await self._mark_filled(order, fill)

            if remaining > Decimal("0"):
                log.info(
                    "fill_watcher_partial_fill",
                    terminal_order_id=order.id,
                    filled=str(filled_sz),
                    remaining=str(remaining),
                )
                await self._push_market_fallback(order, size=remaining)
        else:
            # Order cancelled externally (or the coordinator already sent a market)
            await self._mark_status(order, "expired", error_code="external_cancel")
            log.info(
                "fill_watcher_expired",
                terminal_order_id=order.id,
                oid=order.hl_order_id,
                reason="external_cancel",
            )

            # Resolve master_oid + read order_meta NOW, before cleanup
            # removes the order_map entry from Redis.
            master_oid, stop_meta = await self._resolve_stop_meta(order)

            # Was this cancel initiated by the coordinator? Both fill_watcher's
            # own _push_cancel_task and task_generator.generate_cancel set this
            # marker before pushing the cancel task — its presence means we
            # should NOT treat the disappearance as a terminal-side manual cancel.
            coord_initiated = await self._coord_cancel_marker_exists(order)

            # Decide whether to keep the order_map entry alive.
            #
            # Plain entry limits cancelled by the terminal owner (NOT coord-
            # initiated, NOT TP/SL) must keep their order_map entry so the
            # reconciliation MEDIUM tier can persistently report a
            # `missing_order` desync in its tier slot. If we cleaned it up
            # here, MEDIUM would see nothing, the combined desync set would
            # collapse to empty, and reconciliation's auto-resolve cycle
            # would wipe out fill_watcher's direct emission — the operator
            # would only catch the very first cancel, never any subsequent
            # ones, and only inside a brief race window.
            keep_order_map_for_medium_tier = (
                master_oid is not None
                and stop_meta is None
                and not coord_initiated
            )

            if not keep_order_map_for_medium_tier:
                # Coordinator cancel, TP/SL, or unresolvable → clean up so
                # reconciliation doesn't keep flagging stale entries.
                await self._cleanup_order_map_with_oid(order, master_oid)

            # After (optional) cleanup: write desync if this was a TP/SL with
            # open position.
            if master_oid is not None and stop_meta is not None:
                await self._emit_missing_stop_desync(
                    order, master_oid, stop_meta, reason="external_cancel"
                )
            elif keep_order_map_for_medium_tier:
                # Plain entry limit cancelled by the terminal owner while the
                # coordinator still expected it to be resting → flag the
                # terminal so further copy tasks for this (coin, side) are
                # gated until the operator clears the desync. The direct
                # emission gives sub-tick feedback; the MEDIUM tier (now
                # backed by the still-present order_map entry) keeps the
                # desync alive across reconciliation cycles.
                await self._emit_missing_order_desync(
                    order, master_oid, reason="external_cancel"
                )

    # ------------------------------------------------------------------
    # Case 2: order timed out (still on exchange but too old)
    # ------------------------------------------------------------------

    async def _handle_timeout(self, order: PlacedOrder) -> None:
        """Cancel the resting limit; push market fallback if drift exists.

        TP/SL orders (stop_meta is not None) are NEVER cancelled here even if
        the follower already has a position — they are supposed to protect that
        position.  For such orders we simply release the lock so the next tick
        re-evaluates; the FILL_TIMEOUT_S guard only makes sense for entry-copy
        limit orders that have drifted.
        """
        # Check whether the follower already has a position (drift already fixed)
        follower_sz = await self._get_follower_position_size(
            order.master_id, order.terminal_id, order.coin
        )
        if follower_sz > Decimal("0"):
            # Resolve stop_meta first — needed to distinguish entry vs TP/SL.
            master_oid, stop_meta = await self._resolve_stop_meta(order)

            if stop_meta is not None:
                # This is a TP or SL resting on the exchange protecting an open
                # position.  Do NOT cancel it — just release the lock and let
                # the next tick re-check.  Reconciliation / SLOW tier will
                # handle any true desync independently.
                lock_key = f"fill_watcher:lock:{order.id}"
                await self.redis.delete(lock_key)
                log.debug(
                    "fill_watcher_tpsl_timeout_skip",
                    terminal_order_id=order.id,
                    oid=order.hl_order_id,
                    coin=order.coin,
                    tpsl=stop_meta.get("tpsl"),
                    follower_position=str(follower_sz),
                )
                return

            # Plain entry limit order — position already exists via another
            # path (e.g. market fallback already executed).  Cancel the stale
            # limit so it doesn't accidentally open a second position.
            await self._push_cancel_task(order, resolved_master_oid=master_oid)
            await self._mark_status(order, "expired", error_code="position_exists")
            log.info(
                "fill_watcher_cancel_stale",
                terminal_order_id=order.id,
                oid=order.hl_order_id,
                follower_position=str(follower_sz),
            )
            return

        # Check whether the master still has a matching position
        master_side, master_sz = await self._get_master_position(
            order.master_id, order.coin
        )
        has_master_position = (
            master_sz > Decimal("0") and master_side == order.side
        )

        if not has_master_position and await self._master_order_active(order):
            # Master's limit is still resting on its exchange (the coordinator's
            # order_map entry hasn't been cleaned up by master cancel cascade).
            # The follower's mirror should keep resting until the master either
            # cancels or fills — do not let the local timeout kill it.
            lock_key = f"fill_watcher:lock:{order.id}"
            await self.redis.delete(lock_key)
            log.debug(
                "fill_watcher_timeout_master_still_resting",
                terminal_order_id=order.id,
                oid=order.hl_order_id,
                coin=order.coin,
            )
            return

        await self._push_cancel_task(order)

        if has_master_position:
            await self._push_market_fallback(order)
            await self._mark_status(order, "forced_market", error_code="limit_timeout")
            log.info(
                "fill_watcher_market_fallback",
                terminal_order_id=order.id,
                oid=order.hl_order_id,
                coin=order.coin,
                master_side=master_side,
                master_size=str(master_sz),
            )
        else:
            await self._mark_status(order, "expired", error_code="limit_timeout")
            log.info(
                "fill_watcher_timeout_no_master_pos",
                terminal_order_id=order.id,
                oid=order.hl_order_id,
                coin=order.coin,
            )
        await self._clear_medium_tier_slot_entry(
            order,
            desync_type="missing_order",
            coin=order.coin,
            side="long" if "Long" in (order.direction or "") else "short",
        )

    # ------------------------------------------------------------------
    # Stop-meta resolution helper
    # ------------------------------------------------------------------

    async def _resolve_stop_meta(
        self, order: PlacedOrder
    ) -> tuple[int | None, dict | None]:
        """Scan order_map to find the master_oid for this follower order, then
        read order_meta.  Returns (master_oid, meta_dict) or (None, None).

        Why not use order.master_exchange_oid from the DB join?
        MasterOrder.oid stores the exchange OID of the master's entry order,
        not the TP/SL trigger order.  For trigger orders the outerjoin may
        return None (no MasterOrder row) or the wrong OID if the TerminalOrder
        was linked to the fill's MasterOrder rather than the trigger's.
        The only reliable source is the Redis order_map which is keyed by the
        trigger's exchange OID.

        We always scan by hl_order_id — never trust master_exchange_oid from
        the DB for TP/SL orders.
        """
        if order.hl_order_id is None:
            log.debug(
                "fill_watcher_stop_meta_skip_no_hl_oid",
                terminal_order_id=order.id,
            )
            return None, None

        master_oid = await self._resolve_master_oid(
            order.master_id, order.terminal_id, order.hl_order_id
        )
        if master_oid is None:
            log.debug(
                "fill_watcher_stop_meta_oid_not_found",
                terminal_order_id=order.id,
                master_id=order.master_id,
                terminal_id=order.terminal_id,
                follower_oid=order.hl_order_id,
            )
            return None, None

        try:
            meta_raw = await self.redis.hget(
                _ORDER_META_KEY.format(
                    master_id=order.master_id, master_oid=master_oid
                ),
                str(order.terminal_id),
            )
        except Exception as exc:
            log.warning(
                "fill_watcher_stop_meta_read_error",
                terminal_order_id=order.id,
                master_oid=master_oid,
                error=str(exc),
            )
            return master_oid, None

        if not meta_raw:
            log.debug(
                "fill_watcher_stop_meta_empty",
                terminal_order_id=order.id,
                master_oid=master_oid,
                terminal_id=order.terminal_id,
            )
            return master_oid, None

        try:
            meta: dict = orjson.loads(meta_raw)
        except Exception as exc:
            log.warning(
                "fill_watcher_stop_meta_parse_error",
                terminal_order_id=order.id,
                master_oid=master_oid,
                error=str(exc),
            )
            return master_oid, None

        tpsl = meta.get("tpsl")
        log.debug(
            "fill_watcher_stop_meta_resolved",
            terminal_order_id=order.id,
            master_oid=master_oid,
            tpsl=tpsl,
            has_position_side=bool(meta.get("position_side")),
        )
        # Return meta only if it's actually a TP/SL entry
        if not tpsl:
            return master_oid, None
        return master_oid, meta

    # ------------------------------------------------------------------
    # Cleanup helper that accepts a pre-resolved master_oid
    # ------------------------------------------------------------------

    async def _cleanup_order_map_with_oid(
        self, order: PlacedOrder, master_oid: int | None
    ) -> None:
        """Remove order_map / order_meta entries given an already-resolved master_oid.

        Call this after _resolve_stop_meta so we don't run a second SCAN.
        If master_oid is None the cleanup is skipped (nothing to remove).
        """
        if master_oid is None:
            return

        tid = str(order.terminal_id)
        try:
            pipe = self.redis.pipeline()
            pipe.hdel(
                _ORDER_MAP_KEY.format(master_id=order.master_id, master_oid=master_oid),
                tid,
            )
            pipe.hdel(
                _ORDER_META_KEY.format(master_id=order.master_id, master_oid=master_oid),
                tid,
            )
            if order.hl_order_id is not None:
                pipe.hdel(
                    _REV_ORDER_MAP_KEY.format(
                        master_id=order.master_id, terminal_id=order.terminal_id
                    ),
                    str(order.hl_order_id),
                )
            await pipe.execute()
            log.info(
                "order_map_removed",
                master_id=order.master_id,
                master_oid=master_oid,
                terminal_id=order.terminal_id,
            )
        except Exception as exc:
            log.warning(
                "fill_watcher_order_map_cleanup_error",
                terminal_order_id=order.id,
                master_oid=master_oid,
                error=str(exc),
            )

    # ------------------------------------------------------------------
    # Coordinator-cancel detection helpers
    # ------------------------------------------------------------------

    async def _coord_cancel_marker_exists(self, order: PlacedOrder) -> bool:
        """Return True if the cancel of `order` was initiated by the coordinator.

        Both fill_watcher's own ``_push_cancel_task`` and
        ``task_generator.generate_cancel`` set the
        ``fill_watcher_cancel:{master_id}:{terminal_id}:{follower_oid}`` marker
        before pushing a cancel task.  Its presence means the disappearance of
        the order is expected and must NOT be treated as a terminal-side
        manual cancel for desync purposes.
        """
        if order.hl_order_id is None:
            return False
        marker_key = (
            f"fill_watcher_cancel:{order.master_id}"
            f":{order.terminal_id}:{order.hl_order_id}"
        )
        try:
            return bool(await self.redis.exists(marker_key))
        except Exception as exc:
            log.warning(
                "fill_watcher_cancel_marker_check_error",
                terminal_order_id=order.id,
                error=str(exc),
            )
            return False

    async def _master_order_active(self, order: PlacedOrder) -> bool:
        """Return True if the master's source order is still active (not cancelled).

        Uses the Redis ``master:{master_id}:order_map:{master_oid}`` hash as a
        proxy: the entry is removed by ``result_consumer`` only after the
        terminal-side cancel fan-out (triggered by master's ``order_canceled``
        event) completes.  If the entry is still present, the master's limit
        is presumed to still be resting on the exchange and the follower's
        mirror should not be cancelled by the local 60-second timeout.
        """
        if order.hl_order_id is None:
            return False
        master_oid = await self._resolve_master_oid(
            order.master_id, order.terminal_id, order.hl_order_id
        )
        if master_oid is None:
            return False
        try:
            return bool(
                await self.redis.hexists(
                    _ORDER_MAP_KEY.format(
                        master_id=order.master_id, master_oid=master_oid
                    ),
                    str(order.terminal_id),
                )
            )
        except Exception as exc:
            log.warning(
                "fill_watcher_master_order_check_error",
                terminal_order_id=order.id,
                error=str(exc),
            )
            return False

    # ------------------------------------------------------------------
    # Direct desync write: missing_order (entry limit cancelled by terminal)
    # ------------------------------------------------------------------

    async def _emit_missing_order_desync(
            self,
            order: PlacedOrder,
            master_oid: int,
            reason: str,
    ) -> None:
        """Seed MEDIUM tier slot + DB for a missing_order desync.

        Does NOT write the combined Redis key — reconciliation assembles it
        from tier slots.  Seeding the MEDIUM slot immediately ensures FAST tier
        sees a known state on its next cycle.
        """
        # Derive position_side from direction first, fall back to exchange side field.
        # order.side is "B" (buy=long) or "A" (ask/sell=short) — always present.
        if order.direction and "Long" in order.direction:
            position_side = "long"
        elif order.direction and "Short" in order.direction:
            position_side = "short"
        elif order.side == "B":
            position_side = "long"
        elif order.side == "A":
            position_side = "short"
        else:
            log.warning(
                "fill_watcher_missing_order_no_side",
                terminal_order_id=order.id,
                direction=order.direction,
                side=order.side,
            )
            position_side = "short"  # last-resort default

        log.warning(
            "fill_watcher_missing_order_detected",
            terminal_order_id=order.id,
            master_id=order.master_id,
            terminal_id=order.terminal_id,
            coin=order.coin,
            side=position_side,
            master_oid=master_oid,
            follower_oid=order.hl_order_id,
            reason=reason,
        )

        desync_entry = {
            "type": "missing_order",
            "coin": order.coin,
            "side": position_side,
            "position_side": position_side,
            "master_oid": master_oid,
            "follower_oid": order.hl_order_id,
            "reason": reason,
            "source": "fill_watcher",
        }

        await self._seed_medium_tier_slot(order, desync_entry)

        async with self.session_factory() as session:
            try:
                existing_row = await session.scalar(
                    select(TerminalDesync.id).where(
                        TerminalDesync.terminal_id == order.terminal_id,
                        TerminalDesync.master_id == order.master_id,
                        TerminalDesync.desync_type == "missing_order",
                        TerminalDesync.coin == order.coin,
                        TerminalDesync.position_side == position_side,
                        # Discriminate by master_oid so two cancelled orders on the
                        # same coin+side produce two separate open DB rows.
                        TerminalDesync.detail["master_oid"].astext == str(master_oid),
                        TerminalDesync.resolved_at.is_(None),
                    ).limit(1)
                )
                if not existing_row:
                    session.add(
                        TerminalDesync(
                            terminal_id=order.terminal_id,
                            master_id=order.master_id,
                            desync_type="missing_order",
                            coin=order.coin,
                            position_side=position_side,
                            detail=desync_entry,
                        )
                    )
                    await session.commit()
                    log.info(
                        "fill_watcher_missing_order_db_written",
                        terminal_id=order.terminal_id,
                        master_id=order.master_id,
                        coin=order.coin,
                        side=position_side,
                        master_oid=master_oid,
                    )
                else:
                    await session.rollback()
                    log.debug(
                        "fill_watcher_missing_order_db_already_exists",
                        terminal_id=order.terminal_id,
                        master_id=order.master_id,
                        coin=order.coin,
                        side=position_side,
                        master_oid=master_oid,
                    )
            except Exception as exc:
                await session.rollback()
                log.error(
                    "fill_watcher_missing_order_db_error",
                    terminal_order_id=order.id,
                    error=str(exc),
                )

    # ------------------------------------------------------------------
    # Direct desync write: missing_stops
    # ------------------------------------------------------------------

    async def _emit_missing_stop_desync(
            self,
            order: PlacedOrder,
            master_oid: int,
            stop_meta: dict,
            reason: str,
    ) -> None:
        """Seed MEDIUM tier slot + DB for a missing_stops desync.

        Does NOT write the combined Redis key.
        """
        tpsl: str = stop_meta["tpsl"]
        position_side: str | None = stop_meta.get("position_side")

        if not position_side:
            log.warning(
                "fill_watcher_missing_stop_no_position_side",
                terminal_order_id=order.id,
                master_id=order.master_id,
                terminal_id=order.terminal_id,
                master_oid=master_oid,
                coin=order.coin,
                tpsl=tpsl,
            )
            return

        # follower_sz = await self._get_follower_position_size(
        #     order.master_id, order.terminal_id, order.coin
        # )
        # if follower_sz <= Decimal("0"):
        #     log.debug(
        #         "fill_watcher_missing_stop_position_gone",
        #         terminal_order_id=order.id,
        #         coin=order.coin,
        #         tpsl=tpsl.upper(),
        #     )
        #     return

        log.warning(
            "fill_watcher_missing_stop_detected",
            terminal_order_id=order.id,
            master_id=order.master_id,
            terminal_id=order.terminal_id,
            coin=order.coin,
            tpsl=tpsl.upper(),
            position_side=position_side,
            # follower_size=str(follower_sz),
            reason=reason,
        )

        desync_entry = {
            "type": "missing_stops",
            "coin": order.coin,
            "side": position_side,
            "position_side": position_side,
            "missing_types": [tpsl.upper()],
            "stops": [
                {
                    "master_oid": master_oid,
                    "follower_oid": order.hl_order_id,
                    "stop_type": tpsl.upper(),
                    "master_price": stop_meta.get("price"),
                    "reason": reason,
                }
            ],
            "source": "fill_watcher",  # ← marks this as fill_watcher-owned
        }

        # ── Seed MEDIUM tier slot ─────────────────────────────────────────────
        await self._seed_medium_tier_slot(order, desync_entry)

        # ── PostgreSQL — merge into existing row when present ─────────────────
        async with self.session_factory() as session:
            try:
                existing = (await session.execute(
                    select(TerminalDesync).where(
                        TerminalDesync.terminal_id == order.terminal_id,
                        TerminalDesync.master_id == order.master_id,
                        TerminalDesync.desync_type == "missing_stops",
                        TerminalDesync.coin == order.coin,
                        TerminalDesync.position_side == position_side,
                        TerminalDesync.resolved_at.is_(None),
                    ).limit(1)
                )).scalar_one_or_none()

                if existing is None:
                    session.add(
                        TerminalDesync(
                            terminal_id=order.terminal_id,
                            master_id=order.master_id,
                            desync_type="missing_stops",
                            coin=order.coin,
                            position_side=position_side,
                            detail=desync_entry,
                        )
                    )
                    await session.commit()
                    log.info(
                        "fill_watcher_missing_stop_db_written",
                        terminal_id=order.terminal_id,
                        master_id=order.master_id,
                        coin=order.coin,
                        tpsl=tpsl.upper(),
                        position_side=position_side,
                    )
                else:
                    cur_detail = dict(existing.detail or {})
                    cur_types = set(cur_detail.get("missing_types") or [])
                    new_types = set(desync_entry.get("missing_types") or [])
                    cur_stops = list(cur_detail.get("stops") or [])
                    cur_oids = {s.get("master_oid") for s in cur_stops}
                    new_stops = [
                        s for s in desync_entry.get("stops") or []
                        if s.get("master_oid") not in cur_oids
                    ]
                    if not new_types.issubset(cur_types) or new_stops:
                        cur_detail["missing_types"] = sorted(cur_types | new_types)
                        cur_detail["stops"] = cur_stops + new_stops
                        # Re-assign so SQLAlchemy detects the JSONB change.
                        existing.detail = cur_detail
                        await session.commit()
                        log.info(
                            "fill_watcher_missing_stop_db_merged",
                            terminal_id=order.terminal_id,
                            master_id=order.master_id,
                            coin=order.coin,
                            position_side=position_side,
                            added_tpsl=tpsl.upper(),
                            missing_types=cur_detail["missing_types"],
                        )
                    else:
                        await session.rollback()
                        log.debug(
                            "fill_watcher_missing_stop_db_already_exists",
                            terminal_id=order.terminal_id,
                            master_id=order.master_id,
                            coin=order.coin,
                            tpsl=tpsl.upper(),
                        )
            except Exception as exc:
                await session.rollback()
                log.error(
                    "fill_watcher_missing_stop_db_error",
                    terminal_order_id=order.id,
                    error=str(exc),
                )

    # ------------------------------------------------------------------
    # Task builders
    # ------------------------------------------------------------------

    async def _push_cancel_task(
        self,
        order: PlacedOrder,
        *,
        resolved_master_oid: int | None = None,
    ) -> None:
        """Push a cancel CopyTask to the urgent queue.

        `resolved_master_oid` — if already resolved upstream (e.g. from
        _resolve_stop_meta), pass it here to avoid a duplicate SCAN.
        When None we fall back to order.master_exchange_oid or a fresh SCAN.
        """
        meta = await self._get_coin_meta(order.coin)
        if meta is None:
            log.warning("fill_watcher_cancel_meta_missing", coin=order.coin)
            return

        # Determine master_exchange_oid for result_consumer cleanup.
        # Priority: caller-supplied > DB join value > SCAN fallback.
        # We always prefer the SCAN-based value for TP/SL because DB join
        # (MasterOrder.oid) may point to the entry order, not the trigger.
        if resolved_master_oid is not None:
            master_exchange_oid = resolved_master_oid
        else:
            master_exchange_oid = order.master_exchange_oid
            if master_exchange_oid is None and order.hl_order_id is not None:
                master_exchange_oid = await self._resolve_master_oid(
                    order.master_id, order.terminal_id, order.hl_order_id
                )

        nonce = await self.nonce_manager.get_nonce(order.agent_address)
        task = CopyTask(
            master_id=order.master_id,
            master_order_id=order.master_order_id or 0,
            task_type="cancel",
            coin=order.coin,
            side=order.side,
            direction="cancel",
            master_price=str(order.master_price or "0"),
            master_size=str(order.size or "0"),
            leverage=order.leverage or 1,
            terminal_id=order.terminal_id,
            wallet_address=order.wallet_address,
            agent_address=order.agent_address,
            agent_key_encrypted=order.agent_key_encrypted,
            amount=str(order.amount),
            ratio=order.ratio,
            balance=str(order.balance),
            margin_used=str(order.margin_used),
            asset_index=meta["asset_index"],
            sz_decimals=meta["sz_decimals"],
            max_leverage=meta["max_leverage"],
            nonce=nonce,
            master_oid=master_exchange_oid,
            follower_oid=order.hl_order_id,
            platform=order.platform,
            platform_config=order.platform_config,
        )
        await self.redis.lpush(_URGENT_QUEUE, task_to_bytes(task))
        # Marker so generate_cancel can skip this follower_oid if master's
        # order_canceled WS event arrives before result_consumer finishes cleanup.
        marker_key = (
            f"fill_watcher_cancel:{order.master_id}"
            f":{order.terminal_id}:{order.hl_order_id}"
        )
        await self.redis.set(marker_key, "1", ex=300)
        log.debug(
            "fill_watcher_cancel_pushed",
            terminal_order_id=order.id,
            follower_oid=order.hl_order_id,
            master_oid=master_exchange_oid,
        )

    async def _push_market_fallback(
        self, order: PlacedOrder, *, size: Decimal | None = None
    ) -> None:
        """Push a market CopyTask to catch up with the master's position."""
        meta = await self._get_coin_meta(order.coin)
        if meta is None:
            log.warning("fill_watcher_market_meta_missing", coin=order.coin)
            return

        current_price = await self._get_current_mid(order.coin)
        if current_price is None:
            log.warning(
                "fill_watcher_market_no_mid",
                coin=order.coin,
                terminal_order_id=order.id,
            )
            return

        fallback_sz = size if size is not None else (order.size or Decimal("0"))
        quantize = Decimal(10) ** -meta["sz_decimals"]
        fallback_sz = fallback_sz.quantize(quantize, rounding=ROUND_DOWN)
        if fallback_sz <= Decimal("0"):
            log.warning(
                "fill_watcher_market_zero_size",
                terminal_order_id=order.id,
            )
            return

        nonce = await self.nonce_manager.get_nonce(order.agent_address)
        is_close = order.direction.startswith("Close")
        task = CopyTask(
            master_id=order.master_id,
            master_order_id=order.master_order_id or 0,
            task_type="market",
            coin=order.coin,
            side=order.side,
            direction=order.direction,
            # ratio=1 so the executor uses fallback_sz directly without scaling
            master_price=str(current_price),
            master_size=str(fallback_sz),
            leverage=order.leverage or 1,
            terminal_id=order.terminal_id,
            wallet_address=order.wallet_address,
            agent_address=order.agent_address,
            agent_key_encrypted=order.agent_key_encrypted,
            amount=str(order.amount),
            ratio=1,
            balance=str(order.balance),
            margin_used=str(order.margin_used),
            asset_index=meta["asset_index"],
            sz_decimals=meta["sz_decimals"],
            max_leverage=meta["max_leverage"],
            nonce=nonce,
            is_close=is_close,
            reduce_only=is_close,
            platform=order.platform,
            platform_config=order.platform_config,
        )
        await self.redis.lpush(_TASK_QUEUE, task_to_bytes(task))
        log.info(
            "fill_watcher_market_pushed",
            terminal_order_id=order.id,
            coin=order.coin,
            size=str(fallback_sz),
            price=str(current_price),
            is_partial=size is not None,
        )

    # ------------------------------------------------------------------
    # DB updates
    # ------------------------------------------------------------------

    async def _mark_filled(self, order: PlacedOrder, fill: dict[str, Any]) -> None:
        """Promote a 'placed' TerminalOrder to 'filled' using exchange fill data."""
        filled_sz = Decimal(str(fill.get("sz", "0")))
        avg_px = Decimal(str(fill.get("px", str(order.master_price or "0"))))

        async with self.session_factory() as session:
            try:
                await session.execute(
                    update(TerminalOrder)
                    .where(
                        TerminalOrder.id == order.id,
                        TerminalOrder.status == "placed",  # guard: don't overwrite
                    )
                    .values(status="filled", filled_size=filled_sz, price=avg_px)
                )
                await session.commit()
            except Exception as exc:
                await session.rollback()
                log.error(
                    "fill_watcher_mark_filled_error",
                    terminal_order_id=order.id,
                    error=str(exc),
                )
                return

        now_ms = int(time.time() * 1000)
        enrich = FillEnrichTask(
            terminal_order_id=order.id,
            wallet_address=order.wallet_address,
            agent_address=order.agent_address,
            agent_key_encrypted=order.agent_key_encrypted,
            platform=order.platform,
            platform_config=order.platform_config,
            hl_order_id=order.hl_order_id,
            coin=order.coin,
            start_time_ms=int(order.created_at.timestamp() * 1000),
            attempt=0,
            next_try_ms=now_ms + _FILL_ENRICH_DELAY_MS,
        )
        await self.redis.lpush(_FILL_ENRICH_QUEUE, enrich_task_to_bytes(enrich))

        await self._clear_medium_tier_slot_entry(
            order,
            desync_type="missing_order",
            coin=order.coin,
            side="long" if "Long" in (order.direction or "") else "short",
        )

    async def _mark_status(
        self,
        order: PlacedOrder,
        status: str,
        *,
        error_code: str | None = None,
    ) -> None:
        values: dict[str, Any] = {"status": status}
        if error_code:
            values["error_code"] = error_code

        async with self.session_factory() as session:
            try:
                await session.execute(
                    update(TerminalOrder)
                    .where(
                        TerminalOrder.id == order.id,
                        TerminalOrder.status == "placed",  # guard
                    )
                    .values(**values)
                )
                await session.commit()
            except Exception as exc:
                await session.rollback()
                log.error(
                    "fill_watcher_mark_status_error",
                    terminal_order_id=order.id,
                    status=status,
                    error=str(exc),
                )

    async def _cleanup_order_map(self, order: PlacedOrder) -> None:
        """Remove order_map / order_meta entries for an externally-cancelled order.

        TP/SL trigger orders may have master_exchange_oid=None in the DB
        (no MasterOrder row), so we fall back to _resolve_master_oid scan.
        Errors are non-fatal — reconciliation will TTL-clean stale entries
        within one cycle once the grace period passes.

        Prefer _cleanup_order_map_with_oid when master_oid is already known
        (avoids a redundant SCAN).
        """
        master_oid = order.master_exchange_oid
        if master_oid is None and order.hl_order_id is not None:
            master_oid = await self._resolve_master_oid(
                order.master_id, order.terminal_id, order.hl_order_id
            )
        await self._cleanup_order_map_with_oid(order, master_oid)

    # ------------------------------------------------------------------
    # Redis helpers
    # ------------------------------------------------------------------

    async def _resolve_master_oid(
        self, master_id: int, terminal_id: int, follower_oid: int
    ) -> int | None:
        """Look up master_oid from the reverse index in O(1).

        Replaces the old SCAN of master:{mid}:order_map:* — at 5 k terminals
        that scan could touch thousands of keys on every TP/SL event or
        external cancel.  The reverse index is written by result_consumer
        alongside the forward entry and deleted on cleanup.
        """
        try:
            raw = await self.redis.hget(
                _REV_ORDER_MAP_KEY.format(
                    master_id=master_id, terminal_id=terminal_id
                ),
                str(follower_oid),
            )
        except Exception as exc:
            log.warning(
                "rev_order_map_lookup_error",
                master_id=master_id,
                terminal_id=terminal_id,
                follower_oid=follower_oid,
                error=str(exc),
            )
            return None
        if raw is None:
            return None
        try:
            return int(raw.decode() if isinstance(raw, bytes) else raw)
        except (ValueError, TypeError):
            return None

    async def _get_master_position(
        self, master_id: int, coin: str
    ) -> tuple[str, Decimal]:
        """Return (side, size) from the master's position cache in Redis.

        Supports both storage formats:
          new: field ``"{coin}:B"`` / ``"{coin}:S"`` → plain size string
          old: field ``"{coin}"`` → ``"B:size"`` / ``"S:size"`` (backward compat)
        """
        key = _POSITIONS_KEY.format(master_id=master_id)
        # New format: separate fields for each side
        for ps, label in (("B", "B"), ("S", "S")):
            raw = await self.redis.hget(key, f"{coin}:{ps}")
            if raw:
                decoded = raw.decode() if isinstance(raw, bytes) else raw
                try:
                    return label, Decimal(decoded)
                except Exception:
                    pass
        # Old format fallback
        raw = await self.redis.hget(key, coin)
        if not raw:
            return "", Decimal("0")
        decoded = raw.decode() if isinstance(raw, bytes) else raw
        try:
            side, sz = decoded.split(":")
            return side, Decimal(sz)
        except ValueError:
            return "", Decimal("0")

    async def _get_follower_position_size(
        self, master_id: int, terminal_id: int, coin: str
    ) -> Decimal:
        """Return the follower's current absolute position size for ``coin``.

        Reads from the Redis follower cache (``followers:master:<id>`` hash).
        Returns 0 if the cache entry is missing or has no position.
        """
        key = f"{_FOLLOWERS_PREFIX}{master_id}"
        raw = await self.redis.hget(key, str(terminal_id))
        if not raw:
            return Decimal("0")
        try:
            follower: dict = orjson.loads(raw)
        except Exception:
            return Decimal("0")
        position_sizes: dict = follower.get("position_sizes") or {}
        raw_sz = position_sizes.get(coin, "0") or "0"
        try:
            return Decimal(str(raw_sz)).copy_abs()
        except Exception:
            return Decimal("0")

    async def _get_current_mid(self, coin: str) -> Decimal | None:
        """Return current mid price from Redis price cache."""
        raw = await self.redis.hget(_MIDS_KEY, coin)
        if not raw:
            return None
        decoded = raw.decode() if isinstance(raw, bytes) else raw
        try:
            return Decimal(decoded)
        except Exception:
            return None

    async def _get_coin_meta(self, coin: str) -> dict[str, Any] | None:
        raw = await self.redis.get(f"{_META_PREFIX}{coin}")
        if not raw:
            return None
        try:
            return orjson.loads(raw)
        except Exception:
            return None

    # ------------------------------------------------------------------
    # DB query
    # ------------------------------------------------------------------

    async def _load_placed_orders(self) -> list[PlacedOrder]:
        """Load all 'placed' TerminalOrders older than MIN_ORDER_AGE_S."""
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=MIN_ORDER_AGE_S)
        stmt = (
            select(
                TerminalOrder.id,
                TerminalOrder.terminal_id,
                TerminalOrder.hl_order_id,
                TerminalOrder.coin,
                TerminalOrder.side,
                TerminalOrder.direction,
                TerminalOrder.size,
                TerminalOrder.master_price,
                TerminalOrder.leverage,
                TerminalOrder.created_at,
                TerminalOrder.master_order_id,
                TerminalOrder.trade_id,
                Terminal.master_id,
                Terminal.wallet_address,
                Terminal.agent_address,
                Terminal.agent_key_encrypted,
                Terminal.amount,
                Terminal.ratio,
                Terminal.balance,
                Terminal.margin_used,
                Terminal.platform,
                Terminal.platform_config,
                MasterOrder.oid.label("master_exchange_oid"),
            )
            .join(Terminal, TerminalOrder.terminal_id == Terminal.id)
            .outerjoin(
                MasterOrder,
                TerminalOrder.master_order_id == MasterOrder.id,
            )
            .where(
                TerminalOrder.status == "placed",
                TerminalOrder.hl_order_id.is_not(None),
                TerminalOrder.created_at < cutoff,
            )
        )
        if self.total_shards > 1:
            stmt = stmt.where(Terminal.master_id % self.total_shards == self.shard_index)
        stmt = stmt.order_by(TerminalOrder.created_at.asc()).limit(MAX_ORDERS_PER_TICK)

        async with self.session_factory() as session:
            try:
                rows = (await session.execute(stmt)).all()
            except Exception as exc:
                log.error("fill_watcher_load_error", error=str(exc))
                return []

        return [
            PlacedOrder(
                id=row.id,
                terminal_id=row.terminal_id,
                hl_order_id=row.hl_order_id,
                coin=row.coin,
                side=row.side,
                direction=row.direction,
                size=row.size,
                master_price=row.master_price,
                leverage=row.leverage,
                created_at=row.created_at,
                master_order_id=row.master_order_id,
                master_exchange_oid=row.master_exchange_oid,
                trade_id=row.trade_id,
                master_id=row.master_id,
                wallet_address=row.wallet_address,
                agent_address=row.agent_address,
                agent_key_encrypted=row.agent_key_encrypted,
                amount=row.amount,
                ratio=row.ratio,
                balance=row.balance,
                margin_used=row.margin_used,
                platform=row.platform,
                platform_config=row.platform_config,
            )
            for row in rows
        ]

    # Проблема: MEDIUM-слот заполнен fill_watcher'ом, но FAST-слот = None.
    # MEDIUM/SLOW видят FAST=None + heartbeat alive → indeterminate → stall 137s.
    #
    # Решение: при сидировании MEDIUM-слота одновременно инициализировать
    # FAST-слот пустым маркером [] через SET NX (только если ключа ещё нет).
    # [] означает "FAST запускался и ничего не нашёл" — это корректно,
    # потому что реальный FAST-скан перепишет его при следующем цикле.
    # Если FAST-слот уже существует — не трогать (NX гарантирует это).
    #
    # Используем pipeline вместо второго eval: NX-SET на FAST-слот + eval на MEDIUM.
    async def _seed_medium_tier_slot(
            self,
            order: PlacedOrder,
            desync_entry: dict,
    ) -> None:
        """Write desync_entry into the MEDIUM tier slot via _LUA_TIER_MERGE.

        Additionally initialises the FAST tier slot with [] via SET NX if it
        does not yet exist.  This prevents the pair from falling into
        indeterminate state (FAST=None, heartbeat alive) while waiting up to
        _FAST_SHARD_N × FAST_INTERVAL_S seconds for the safety-net sweep to
        visit this terminal's shard.

        The FAST slot is written with the same TTL as the MEDIUM slot so it
        does not outlive the MEDIUM slot and confuse the classifier.  The real
        FAST scan will overwrite it (SET, not NX) on its next cycle.
        """
        tid = order.terminal_id
        mid = order.master_id

        slot_key = _DESYNC_TIER_SLOT_KEY.format(
            tier="medium", terminal_id=tid, master_id=mid
        )
        fast_slot_key = _DESYNC_TIER_SLOT_KEY.format(
            tier="fast", terminal_id=tid, master_id=mid
        )

        try:
            existing_raw = await self.redis.get(slot_key)
            existing: list[dict] = []
            if existing_raw:
                try:
                    existing = orjson.loads(existing_raw)
                except Exception:
                    existing = []
        except Exception as exc:
            log.warning(
                "fill_watcher_seed_slot_read_error",
                terminal_id=tid, master_id=mid, error=str(exc),
            )
            existing = []

        # missing_stops entries store master_oid inside stops[*], not at top
        # level — dedup must merge missing_types/stops into a per-(coin, side)
        # bucket so a TP cancel after an SL cancel (or vice versa) is not
        # silently dropped.
        if desync_entry.get("type") == "missing_stops":
            bucket = next(
                (
                    d for d in existing
                    if d.get("type") == "missing_stops"
                    and d.get("coin") == desync_entry.get("coin")
                    and d.get("side") == desync_entry.get("side")
                ),
                None,
            )
            if bucket is None:
                existing.append(desync_entry)
            else:
                cur_oids = {
                    s.get("master_oid") for s in bucket.get("stops") or []
                }
                new_stops = [
                    s for s in desync_entry.get("stops") or []
                    if s.get("master_oid") not in cur_oids
                ]
                if new_stops:
                    bucket.setdefault("stops", []).extend(new_stops)
                bucket["missing_types"] = sorted(
                    set(bucket.get("missing_types") or [])
                    | set(desync_entry.get("missing_types") or [])
                )
        else:
            already = any(
                d.get("type") == desync_entry.get("type")
                and d.get("coin") == desync_entry.get("coin")
                and d.get("side") == desync_entry.get("side")
                and d.get("master_oid") == desync_entry.get("master_oid")
                for d in existing
            )
            if not already:
                existing.append(desync_entry)

        payload = orjson.dumps(existing)

        try:
            pipe = self.redis.pipeline()
            # FAST slot: SET NX [] с правильным TTL из reconciliation.
            # Было _TIER_SLOT_TTL_MEDIUM (180s) — истекал раньше чем FAST sweep
            # успевал его переписать, вгоняя пару обратно в indeterminate.
            pipe.set(fast_slot_key, b"[]", nx=True, ex=_TIER_SLOT_TTL_FAST)
            await pipe.execute()

            await self.redis.eval(
                _LUA_TIER_MERGE,
                3,
                _DESYNC_TIER_SLOT_KEY.format(tier="fast", terminal_id=tid, master_id=mid),
                _DESYNC_TIER_SLOT_KEY.format(tier="medium", terminal_id=tid, master_id=mid),
                _DESYNC_TIER_SLOT_KEY.format(tier="slow", terminal_id=tid, master_id=mid),
                payload,
                str(_TIER_SLOT_TTL_MEDIUM),
                str(_MEDIUM_TIER_IDX),
            )
            log.info(
                "fill_watcher_medium_slot_seeded",
                terminal_id=tid, master_id=mid,
                desync_type=desync_entry.get("type"),
                coin=desync_entry.get("coin"),
                slot_size=len(existing),
            )
        except Exception as exc:
            log.warning(
                "fill_watcher_seed_slot_write_error",
                terminal_id=tid, master_id=mid, error=str(exc),
            )

    # ── New method B: add to FillWatcher class ───────────────────────────────────

    async def _clear_medium_tier_slot_entry(
            self,
            order: PlacedOrder,
            desync_type: str,
            coin: str,
            side: str,
    ) -> None:
        """Remove a specific fill_watcher entry from the MEDIUM tier slot.

        Writes [] (meaningful empty marker) if the last entry is removed so
        the pair doesn't fall back into indeterminate state.
        """
        tid = order.terminal_id
        mid = order.master_id

        slot_key = _DESYNC_TIER_SLOT_KEY.format(
            tier="medium", terminal_id=tid, master_id=mid
        )
        try:
            existing_raw = await self.redis.get(slot_key)
            if not existing_raw:
                return
            existing: list[dict] = orjson.loads(existing_raw)
        except Exception as exc:
            log.warning(
                "fill_watcher_clear_slot_read_error",
                terminal_id=tid, master_id=mid, error=str(exc),
            )
            return

        updated = [
            d for d in existing
            if not (
                    d.get("type") == desync_type
                    and d.get("coin") == coin
                    and d.get("side") == side
                    and d.get("source") == "fill_watcher"
            )
        ]

        payload = orjson.dumps(updated)  # [] if all entries removed — meaningful
        try:
            await self.redis.eval(
                _LUA_TIER_MERGE,
                3,
                _DESYNC_TIER_SLOT_KEY.format(tier="fast", terminal_id=tid, master_id=mid),
                _DESYNC_TIER_SLOT_KEY.format(tier="medium", terminal_id=tid, master_id=mid),
                _DESYNC_TIER_SLOT_KEY.format(tier="slow", terminal_id=tid, master_id=mid),
                payload,
                str(_TIER_SLOT_TTL_MEDIUM),
                str(_MEDIUM_TIER_IDX),
            )
            log.info(
                "fill_watcher_medium_slot_entry_cleared",
                terminal_id=tid, master_id=mid,
                desync_type=desync_type, coin=coin, side=side,
                remaining=len(updated),
            )
        except Exception as exc:
            log.warning(
                "fill_watcher_clear_slot_write_error",
                terminal_id=tid, master_id=mid, error=str(exc),
            )