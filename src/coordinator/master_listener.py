"""WebSocket listener for a master wallet — userFills, orderUpdates, allMids.

Subscribes to three Hyperliquid WS channels:
  * userFills    — market fills that trigger immediate copy tasks
  * orderUpdates — limit / TP / SL orders placed by the master
  * allMids      — mid-price feed used to filter near-market limit orders

On every fill:
  1. Redis SET NX dedup by tid (survives reconnects).
  2. Update per-coin position tracker (Lua atomic).
  3. Skip if the fill came from an order we already copied.
  4. Call on_fill_callback → persist to DB → fan-out via TaskGenerator.

On every order update (status == "open"):
  1. Redis SET NX dedup by oid.
  2. Resolve full order details via REST (frontendOpenOrders with backoff,
     with openOrders as fallback — prod-task.md improvement #3).
  3. Check local cache before REST (prod-task.md improvement #1).
  4. Classify as limit or trigger (TP/SL).
  5. Call on_order_callback → fan-out via TaskGenerator.

On disconnect: exponential backoff reconnect + missed-fills catch-up via REST.
"""

from __future__ import annotations

import asyncio
import enum
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import orjson
import structlog
import websockets

from src.common.hl_client import HyperliquidClient
from src.common.schemas import HyperliquidFill
from src.coordinator.task_generator import TaskGenerator

log = structlog.get_logger(__name__)

# ── Redis key templates ────────────────────────────────────────────────
_POS_KEY = "master:{master_id}:positions"
_LAST_FILL_TIME_KEY = "master:{master_id}:last_fill_time"
_DEDUP_KEY = "dedup:{tid}"
_DEDUP_TTL = 60 * 60 * 24 * 7
_ORDER_DEDUP_KEY = "order_dedup:{oid}"
_ORDER_DEDUP_TTL = 60 * 60 * 24 * 7
_COPIED_OIDS_KEY = "master:{master_id}:copied_oids"
_MIDS_KEY = "prices:mids"

_MAX_RECONNECT_DELAY = 60.0
_INITIAL_RECONNECT_DELAY = 0.5


class Action(str, enum.Enum):
    PLACE_ORDER = "PLACE_ORDER"
    CANCEL_ORDER = "CANCEL_ORDER"


OnFillCallback = Callable[[int, HyperliquidFill, int], Awaitable[int | None]]
OnOrderCallback = Callable[[Action, dict], Awaitable[None]]


# ── Position tracker ──────────────────────────────────────────────────


class PositionTracker:
    """Tracks per-coin, per-side master positions in a Redis hash via atomic Lua.

    Redis layout: field ``"{coin}:B"`` → long size, ``"{coin}:S"`` → short size.
    Each field stores a plain positive decimal string; the side is encoded in
    the field name so long and short positions on the same coin are independent.
    """

    # ARGV[1] = field (e.g. "BTC:B"), ARGV[2] = signed delta string
    _LUA_APPLY = """
    local cur = tonumber(redis.call('HGET', KEYS[1], ARGV[1])) or 0
    local delta = tonumber(ARGV[2])
    local new = cur + delta
    if new < 1e-8 then
        redis.call('HDEL', KEYS[1], ARGV[1])
        return ''
    else
        redis.call('HSET', KEYS[1], ARGV[1], tostring(new))
        return tostring(new)
    end
    """

    def __init__(self, redis: Any, master_id: int) -> None:
        self._r = redis
        self._key = _POS_KEY.format(master_id=master_id)

    async def get(self, coin: str, order_side: str | None = None) -> tuple[str, Decimal]:
        """Return (pos_side, size) — pos_side is 'B', 'S', or '' if no position.

        When *order_side* is given, returns the position on the side being closed
        (sell "A" closes a long "B"; buy "B" closes a short "S").
        Falls back to whichever position exists when *order_side* is omitted.
        """
        if order_side == "A":
            raw = await self._r.hget(self._key, f"{coin}:B")
            if raw:
                return "B", Decimal(raw.decode() if isinstance(raw, bytes) else raw)
        elif order_side == "B":
            raw = await self._r.hget(self._key, f"{coin}:S")
            if raw:
                return "S", Decimal(raw.decode() if isinstance(raw, bytes) else raw)
        for ps in ("B", "S"):
            raw = await self._r.hget(self._key, f"{coin}:{ps}")
            if raw:
                return ps, Decimal(raw.decode() if isinstance(raw, bytes) else raw)
        return "", Decimal(0)

    async def apply_fill(self, fill: HyperliquidFill) -> tuple[str, Decimal]:
        """Atomically update position and return new (pos_side, size).

        The position side is derived from the fill direction, not its order side:
          Open Long / Close Short → long field (BTC:B)
          Open Short / Close Long → short field (BTC:S)
        Delta is positive for opens and negative for closes.
        """
        fsize = f"{Decimal(fill.sz):.10f}".rstrip("0").rstrip(".")
        if "Long" in fill.dir:
            pos_side = "B"
        else:
            pos_side = "S"
        delta = f"-{fsize}" if fill.dir.startswith("Close") else fsize
        field = f"{fill.coin}:{pos_side}"
        result = await self._r.eval(self._LUA_APPLY, 1, self._key, field, delta)
        if not result:
            return pos_side, Decimal(0)
        if isinstance(result, bytes):
            result = result.decode()
        return pos_side, Decimal(result)


# ── TP/SL classification ──────────────────────────────────────────────


def _classify_tpsl(order: dict, pos_side: str) -> str | None:
    """Return 'tp', 'sl', or None for a trigger order.

    Resolution priority:
    1. Explicit ``tpsl`` field returned by Hyperliquid ("tp" / "sl").
    2. Trigger condition + known position side from PositionTracker.
    3. Trigger condition + order side (buy/sell) when pos_side is not yet
       tracked — handles the race where orderUpdates arrives before userFills.
    """
    if not order.get("isTrigger"):
        return None
    if order.get("triggerPx") is None:
        return None

    # 1. Hyperliquid sets this field explicitly on positionTpsl orders.
    explicit = (order.get("tpsl") or "").lower()
    if explicit in ("tp", "sl"):
        return explicit

    cond = order.get("triggerCondition", "")
    is_above = "above" in cond
    is_below = "below" in cond
    if not (is_above or is_below):
        return None

    # 2. Known position side.
    if pos_side == "B":
        return "tp" if is_above else "sl"
    if pos_side == "S":
        return "tp" if is_below else "sl"

    # 3. Fallback: infer from the order's own side.
    # Closing a long uses side=A (sell): TP fires above, SL fires below.
    # Closing a short uses side=B (buy): TP fires below, SL fires above.
    order_side = order.get("side", "")
    if order_side == "A":
        return "tp" if is_above else "sl"
    if order_side == "B":
        return "tp" if is_below else "sl"

    return None


# ── Main listener ─────────────────────────────────────────────────────


class MasterListener:
    """Streams userFills + orderUpdates + allMids for a single master wallet."""

    def __init__(
        self,
        ws_url: str,
        master_id: int,
        wallet_address: str,
        task_generator: TaskGenerator,
        hl_client: HyperliquidClient,
        redis: Any,
        on_fill_callback: OnFillCallback | None = None,
        on_order_callback: OnOrderCallback | None = None,
        default_leverage: int = 5,
    ) -> None:
        self.ws_url = ws_url
        self.master_id = master_id
        self.wallet_address = wallet_address
        self.task_generator = task_generator
        self.hl_client = hl_client
        self.on_fill_callback = on_fill_callback
        self.on_order_callback = on_order_callback
        self.default_leverage = default_leverage

        self._redis = redis
        self._positions = PositionTracker(redis, master_id)
        # prod-task.md #1: local cache avoids REST on every new-order event
        self._local_orders: dict[int, dict] = {}
        self._fo_cache: tuple[float, list[dict]] | None = None
        self._fo_cache_ttl = 0.5

        self.running = False
        self._ws: Any = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        log.info("listener_start", master_id=self.master_id, wallet=self.wallet_address)
        self.running = True
        delay = _INITIAL_RECONNECT_DELAY
        first_connect = True
        while self.running:
            try:
                await self._connect_and_listen()
                delay = _INITIAL_RECONNECT_DELAY
            except Exception as exc:
                if not self.running:
                    break
                log.warning(
                    "ws_disconnect",
                    master_id=self.master_id,
                    error=str(exc),
                    reconnect_in=delay,
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, _MAX_RECONNECT_DELAY)
                if not first_connect:
                    await self._fetch_missed_fills()
            first_connect = False

    async def stop(self) -> None:
        self.running = False
        if self._ws is not None:
            await self._ws.close()

    # ------------------------------------------------------------------
    # WS loop
    # ------------------------------------------------------------------

    async def _connect_and_listen(self) -> None:
        user = self.wallet_address.lower()
        subs = [
            {"type": "userFills",    "user": user},
            {"type": "orderUpdates", "user": user},
            {"type": "allMids"},
        ]
        async with websockets.connect(self.ws_url) as ws:
            self._ws = ws
            for sub in subs:
                await ws.send(
                    orjson.dumps({"method": "subscribe", "subscription": sub}).decode()
                )
            log.info("ws_connected", master_id=self.master_id)

            async for raw_msg in ws:
                if not self.running:
                    break
                try:
                    msg = orjson.loads(raw_msg)
                except Exception:
                    continue

                channel = msg.get("channel")
                data = msg.get("data")

                try:
                    if channel == "subscriptionResponse":
                        log.info(
                            "ws_sub_confirmed",
                            master_id=self.master_id,
                            type=(data or {}).get("subscription", {}).get("type"),
                        )
                    elif channel == "userFills":
                        await self._handle_user_fills(data)
                    elif channel == "orderUpdates":
                        updates = data if isinstance(data, list) else ([data] if data else [])
                        for u in updates:
                            await self._handle_order_update(u)
                    elif channel == "allMids":
                        mids = (data or {}).get("mids", {})
                        if mids:
                            await self._redis.hset(_MIDS_KEY, mapping=mids)
                except Exception as exc:
                    log.error(
                        "ws_message_error",
                        master_id=self.master_id,
                        channel=channel,
                        error=repr(exc),
                    )

    # ------------------------------------------------------------------
    # userFills
    # ------------------------------------------------------------------

    async def _handle_user_fills(self, data: Any) -> None:
        if not isinstance(data, dict):
            fills = data if isinstance(data, list) else []
        elif data.get("isSnapshot"):
            log.info(
                "userFills_snapshot_skipped",
                master_id=self.master_id,
                count=len(data.get("fills", [])),
            )
            return
        else:
            fills = data.get("fills", [])

        for raw_fill in fills:
            await self._handle_fill(raw_fill)

    async def _handle_fill(self, raw_fill: dict[str, Any]) -> None:
        try:
            await self._process_fill(raw_fill)
        except Exception as exc:
            log.error(
                "fill_handler_error",
                master_id=self.master_id,
                error=repr(exc),
                raw_fill=raw_fill,
            )

    async def _process_fill(self, raw_fill: dict[str, Any]) -> None:
        try:
            fill = HyperliquidFill.model_validate(raw_fill)
        except Exception as exc:
            log.error("fill_parse_error", master_id=self.master_id, error=str(exc))
            return

        # Redis SET NX dedup — survives reconnects, unlike in-memory sets
        dedup_key = _DEDUP_KEY.format(tid=fill.tid)
        was_set = await self._redis.set(dedup_key, "1", nx=True, ex=_DEDUP_TTL)
        if not was_set:
            log.debug("fill_duplicate", master_id=self.master_id, tid=fill.tid)
            return

        # Update position tracker (needed for future classify_tpsl calls)
        await self._positions.apply_fill(fill)
        await self._redis.publish(f"master_change:{self.master_id}", "")

        # Record timestamp for missed-fill recovery on reconnect
        await self._redis.set(
            _LAST_FILL_TIME_KEY.format(master_id=self.master_id), str(fill.time)
        )

        # Fills from a limit/TP/SL order we already copied: still persist the
        # master_orders row (so the trade appears in "Recent trades"), but skip
        # fan-out — the follower's copied order will execute independently.
        copied_key = _COPIED_OIDS_KEY.format(master_id=self.master_id)
        is_copied_order = bool(
            fill.oid and await self._redis.sismember(copied_key, str(fill.oid))
        )
        if is_copied_order:
            log.info(
                "fill_from_copied_order_skip",
                master_id=self.master_id,
                tid=fill.tid,
                oid=fill.oid,
            )

        log.info(
            "fill_received",
            master_id=self.master_id,
            coin=fill.coin,
            direction=fill.dir,
            size=fill.sz,
            price=fill.px,
            tid=fill.tid,
        )

        try:
            leverage, is_cross = await self._get_master_position_meta(fill.coin)

            master_order_id: int | None = None
            if self.on_fill_callback is not None:
                master_order_id = await self.on_fill_callback(
                    self.master_id, fill, leverage
                )
            if master_order_id is None:
                master_order_id = fill.tid

            count = 0
            if not is_copied_order:
                count = await self.task_generator.generate(
                    master_id=self.master_id,
                    fill=fill,
                    master_order_id=master_order_id,
                    leverage=leverage,
                    is_cross=is_cross,
                )
            log.info(
                "fill_processed",
                master_id=self.master_id,
                tid=fill.tid,
                tasks_created=count,
            )
        except Exception as exc:
            log.error(
                "fill_processing_error",
                master_id=self.master_id,
                tid=fill.tid,
                error=str(exc),
            )

    # ------------------------------------------------------------------
    # orderUpdates
    # ------------------------------------------------------------------

    async def _handle_order_update(self, u: dict) -> None:
        if not isinstance(u, dict):
            return
        o = u.get("order", {})
        oid = o.get("oid")
        if oid is None:
            return

        status = u.get("status")
        coin = o.get("coin", "")

        if status == "filled":
            self._local_orders.pop(oid, None)
            return

        if status == "canceled":
            cached = self._local_orders.pop(oid, None)
            # Prefer the enriched side we stored on open; fall back to the
            # side present on the WS order object; last resort is "B".
            side = (cached or {}).get("side") or o.get("side") or "B"
            log.info(
                "order_canceled",
                master_id=self.master_id,
                oid=oid,
                coin=coin,
                side=side,
            )
            if self.on_order_callback:
                await self.on_order_callback(
                    Action.CANCEL_ORDER,
                    {"oid": oid, "coin": coin, "side": side},
                )
            return

        if status != "open":
            return

        # Dedup: each oid should only be dispatched once
        order_dedup_key = _ORDER_DEDUP_KEY.format(oid=oid)
        was_set = await self._redis.set(order_dedup_key, "1", nx=True, ex=_ORDER_DEDUP_TTL)
        if not was_set:
            return

        # prod-task.md #1: local cache before REST
        fo_order = self._local_orders.get(oid) or await self._resolve_order_via_rest(oid)
        if fo_order is None:
            log.warning("order_resolve_miss", master_id=self.master_id, oid=oid, coin=coin)
            return

        # Cache for later cancel/fill events — WS messages on cancel are minimal,
        # we need side/reduceOnly/triggerPx from the original enriched order.
        self._local_orders[oid] = fo_order

        side = fo_order.get("side")
        reduce_only: bool = fo_order.get("reduceOnly", False)
        is_trigger = bool(fo_order.get("isTrigger"))
        trigger_px_raw = fo_order.get("triggerPx")
        limit_px_raw = fo_order.get("limitPx")
        orig_sz = Decimal(str(fo_order.get("origSz", "0")))

        if is_trigger:
            if trigger_px_raw is None:
                return
            pos_side, master_pos_size = await self._positions.get(coin, side)
            leverage, is_cross = await self._get_master_position_meta(coin)
            tpsl = _classify_tpsl(fo_order, pos_side)
            if tpsl is None:
                log.warning(
                    "trigger_classify_failed",
                    master_id=self.master_id,
                    oid=oid,
                    coin=coin,
                    cond=fo_order.get("triggerCondition"),
                    pos_side=pos_side,
                )
                return
            await self._redis.setex(
                f"tpsl_oid:{self.master_id}:{oid}", 86400, tpsl
            )
            order_info = {
                "oid": oid,
                "coin": coin,
                "side": side,
                "size": orig_sz,
                "limit_px": None,
                "trigger_px": str(trigger_px_raw),
                "trigger_condition": fo_order.get("triggerCondition"),
                "tpsl": tpsl,
                "order_type": "trigger",
                "reduce_only": reduce_only,
                "master_position_size": master_pos_size,
                "leverage": leverage,
                "is_cross": is_cross,
            }
        else:
            if limit_px_raw is None:
                return
            _, master_pos_size = await self._positions.get(coin, side)
            leverage, is_cross = await self._get_master_position_meta(coin)
            order_info = {
                "oid": oid,
                "coin": coin,
                "side": side,
                "size": orig_sz,
                "limit_px": str(limit_px_raw),
                "trigger_px": None,
                "trigger_condition": None,
                "tpsl": None,
                "order_type": "limit",
                "reduce_only": reduce_only,
                "master_position_size": master_pos_size,
                "leverage": leverage,
                "is_cross": is_cross,
            }

        log.info(
            "order_open",
            master_id=self.master_id,
            oid=oid,
            coin=coin,
            order_type=order_info["order_type"],
            tpsl=order_info.get("tpsl"),
            limit_px=order_info.get("limit_px"),
            trigger_px=order_info.get("trigger_px"),
        )

        if self.on_order_callback:
            await self.on_order_callback(Action.PLACE_ORDER, order_info)

    # ------------------------------------------------------------------
    # REST resolver (order details)
    # ------------------------------------------------------------------

    async def _resolve_order_via_rest(self, oid: int) -> dict | None:
        """Fetch full order details with backoff retries + openOrders fallback.

        prod-task.md improvements:
          #2 — retry delays (0.1, 0.3, 0.7) instead of a fixed 0.3 s
          #3 — fallback to openOrders when frontendOpenOrders lags
        """
        now = time.monotonic()
        if self._fo_cache and (now - self._fo_cache[0]) < self._fo_cache_ttl:
            for o in self._fo_cache[1]:
                if o.get("oid") == oid:
                    return o

        for delay in (0.1, 0.3, 0.7):
            try:
                orders = await self.hl_client.get_frontend_open_orders(
                    self.wallet_address.lower()
                )
                self._fo_cache = (time.monotonic(), orders)
                for o in orders:
                    if o.get("oid") == oid:
                        return o
            except Exception as exc:
                log.warning("fo_fetch_error", oid=oid, error=str(exc))
            await asyncio.sleep(delay)

        # Fallback: openOrders is sometimes indexed faster than frontendOpenOrders
        try:
            orders = await self.hl_client.get_open_orders(self.wallet_address.lower())
            for o in orders:
                if o.get("oid") == oid:
                    return o
        except Exception as exc:
            log.warning("open_orders_fallback_failed", oid=oid, error=str(exc))

        return None

    # ------------------------------------------------------------------
    # Leverage lookup
    # ------------------------------------------------------------------

    async def _get_master_position_meta(self, coin: str) -> tuple[int, bool]:
        """Return (leverage, is_cross) for ``coin`` from master's clearinghouse state.

        Falls back to (default_leverage, True) on any error.
        """
        try:
            state = await self.hl_client.get_clearinghouse_state(self.wallet_address)
        except Exception as exc:
            log.error("leverage_fetch_error", coin=coin, error=str(exc))
            return self.default_leverage, True

        for pos in state.get("assetPositions", []) or []:
            position = pos.get("position") or {}
            if position.get("coin") != coin:
                continue

            lev = position.get("leverage") or {}
            # HL leverage object: {"type": "cross", "value": 10}
            #                  or {"type": "isolated", "value": 5, "rawUsd": "..."}
            raw_value = lev.get("value", self.default_leverage)
            lev_type = lev.get("type", "cross")
            try:
                leverage = int(raw_value)
            except (TypeError, ValueError):
                leverage = self.default_leverage

            is_cross = lev_type != "isolated"
            return leverage, is_cross

        return self.default_leverage, True

    # ------------------------------------------------------------------
    # Missed-fill recovery
    # ------------------------------------------------------------------

    async def _fetch_missed_fills(self) -> None:
        await self._prefetch_mids()
        last_time_raw = await self._redis.get(
            _LAST_FILL_TIME_KEY.format(master_id=self.master_id)
        )
        if last_time_raw is None:
            return
        if isinstance(last_time_raw, bytes):
            last_time_raw = last_time_raw.decode()
        start_time_ms = int(last_time_raw)
        try:
            fills = await self.hl_client.get_user_fills_by_time(
                self.wallet_address, start_time_ms
            )
            for raw_fill in fills:
                await self._handle_fill(raw_fill)
            log.info(
                "missed_fills_fetched", master_id=self.master_id, count=len(fills)
            )
        except Exception as exc:
            log.error(
                "fetch_missed_fills_failed", master_id=self.master_id, error=str(exc)
            )

    async def _prefetch_mids(self) -> None:
        try:
            existing = await self._redis.hlen(_MIDS_KEY)
            if existing > 0:
                return
            mids = await self.hl_client.get_all_mids()
            if mids:
                await self._redis.hset(_MIDS_KEY, mapping=mids)
            log.info("mids_prefetched", count=len(mids))
        except Exception as exc:
            log.warning("mids_prefetch_failed", error=str(exc))
