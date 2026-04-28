"""Single-task executor for CopyTrade workers.

A :class:`TaskExecutor` takes a :class:`CopyTask` from the coordinator,
runs the full pipeline (decrypt agent key → size + price calc → sign →
``/exchange`` POST → response parse) and returns a :class:`CopyResult`.
The executor never raises — every error path produces a result with
``status`` of ``"failed"`` or ``"skipped"`` and an ``error_code``.

Pre-checks (insufficient margin, zero size) skip the order entirely
without touching the agent key, the Hyperliquid API, or the nonce.
"""

from __future__ import annotations

import asyncio
import time
from decimal import ROUND_DOWN, Decimal
from typing import Any

import structlog

from src.common.crypto import DecryptionError, decrypt_key
from src.common.exchange.asterdex import AsterDexExchangeClient
from src.common.exchange.base import ExchangeClient
from src.common.exchange.pool import ExchangeClientPool
from src.common.schemas import CopyResult, CopyTask
from src.common.signer import sign_order_action

log = structlog.get_logger(__name__)


class TaskExecutor:
    """Executes one :class:`CopyTask` end-to-end."""

    def __init__(
        self,
        exchange_pool: ExchangeClientPool,
        encryption_key: str,
        slippage_bps: int = 50,
        is_mainnet: bool = True,
        price_monitor_max_deviation_bps: int = 50,
    ) -> None:
        self.exchange_pool = exchange_pool
        self.encryption_key = encryption_key
        self.slippage_bps = slippage_bps
        self.is_mainnet = is_mainnet
        self.price_monitor_max_deviation_bps = price_monitor_max_deviation_bps
        self._leverage_cache: dict[tuple[int, str], tuple[int, bool]] = {}

    # ------------------------------------------------------------------
    # Pipeline
    # ------------------------------------------------------------------

    async def execute(self, task: CopyTask) -> CopyResult:
        start_ms = self._now_ms()

        try:
            if task.task_type == "market" and not task.is_close:
                required = self._calc_required_margin(task)
                available = Decimal(task.balance) - Decimal(task.margin_used)
                if required > available:
                    # Snapshot may be stale if a position just closed; verify
                    # with a live exchange call before definitively skipping.
                    live = await self._fetch_live_available_margin(task)
                    if live is not None:
                        available = live
                    if required > available:
                        return self._failed_result(
                            task, start_ms,
                            error_code="insufficient_margin",
                            error_message=f"need {required}, have {available}",
                        )

            private_key = decrypt_key(task.agent_key_encrypted, self.encryption_key)

            # For AsterDex, credentials must be baked into the client so the
            # pool key includes the signer address and each terminal gets its
            # own connection pool with the right credentials.
            platform_config = dict(task.platform_config or {})
            if task.platform == "asterdex":
                platform_config["signer"] = task.agent_address
                platform_config["private_key"] = private_key
                platform_config["user"] = task.wallet_address

            client = self.exchange_pool.get(task.platform, platform_config)

            if task.task_type == "cancel":
                return await self._execute_cancel(task, start_ms, client, private_key)

            # Price-deviation guard: for market opens only, check current mid
            # before placing the IOC.  If the market has moved beyond the
            # configured tolerance the task is deferred (price_pending) and the
            # worker will push it onto the price-monitor queue so it can be
            # re-queued once price returns to range.
            if task.task_type == "market" and not task.is_close:
                if await self._is_price_deviated(task, client):
                    return self._price_pending_result(task, start_ms)

            # We set leverage before any opening order.
            # Triggers (TP/SL) — always reduce_only, leverage does not affect them.
            # We also skip closes — they reduce the existing position.
            if not task.is_close and task.task_type != "trigger":
                await self._ensure_leverage(task, private_key, client)

            size, price = self._calc_order(task)

            if task.task_type == "market" and size <= 0:
                return self._skipped_result(
                    task, start_ms,
                    error_code="zero_size",
                    error_message="calculated size is 0",
                )

            if task.platform == "asterdex":
                payload = self._build_asterdex_order_payload(task, size, price)
            else:
                action = self._build_action(task, size, price)
                payload = sign_order_action(
                    private_key=private_key,
                    action=action,
                    nonce=task.nonce,
                    vault_address=None,
                    is_mainnet=self.is_mainnet,
                )
            response = await client.place_order(payload)
            return await self._parse_response(task, response, size, price, start_ms, client)

        except DecryptionError as exc:
            return self._failed_result(task, start_ms,
                error_code="decryption_error", error_message=str(exc))
        except Exception as exc:
            return self._failed_result(task, start_ms,
                error_code="unexpected_error", error_message=repr(exc))

    async def _execute_cancel(
        self, task: CopyTask, start_ms: int, client: ExchangeClient, private_key: str
    ) -> CopyResult:
        """Cancel the follower's copy of a master limit/trigger order."""
        if task.follower_oid is None:
            return self._skipped_result(
                task,
                start_ms,
                error_code="no_follower_oid",
                error_message="follower_oid not set on cancel task",
            )
        try:
            if task.platform == "asterdex":
                payload = AsterDexExchangeClient.build_cancel_payload(
                    user=task.wallet_address,
                    coin=task.coin,
                    order_id=task.follower_oid,
                )
            else:
                action = {
                    "type": "cancel",
                    "cancels": [{"a": task.asset_index, "o": task.follower_oid}],
                }
                payload = sign_order_action(
                    private_key=private_key,
                    action=action,
                    nonce=task.nonce,
                    vault_address=None,
                    is_mainnet=self.is_mainnet,
                )
            response = await client.cancel_order(payload)
            latency = self._now_ms() - start_ms
            if response.get("status") == "ok":
                return CopyResult(
                    master_id=task.master_id,
                    master_order_id=task.master_order_id,
                    terminal_id=task.terminal_id,
                    task_type="cancel",
                    master_oid=task.master_oid,
                    status="filled",
                    coin=task.coin,
                    side=task.side,
                    direction="cancel",
                    master_price=task.master_price,
                    hl_order_id=task.follower_oid,
                    latency_ms=latency,
                )
            return self._failed_result(
                task, start_ms, error_code="cancel_failed", error_message=str(response)
            )
        except Exception as exc:
            return self._failed_result(
                task, start_ms, error_code="unexpected_error", error_message=repr(exc)
            )

    async def _ensure_leverage(
            self,
            task: CopyTask,
            private_key: str,
            client: ExchangeClient,
    ) -> None:
        """Set follower leverage to match master's, using a per-coin cache.

        Uses a timestamp-based nonce (independent of task.nonce) because
        updateLeverage is a fire-and-forget action that doesn't affect
        the order's nonce sequence. Non-fatal: a failed leverage update is
        logged but never blocks the order — Hyperliquid will use whatever
        leverage was previously set for this coin.
        """
        cache_key = (task.terminal_id, task.coin)
        if self._leverage_cache.get(cache_key) == task.leverage:
            return

        # Clamp to exchange-reported max leverage for this coin
        target_leverage = min(task.leverage, task.max_leverage)

        # updateLeverage nonce is independent — use current time in ms
        lev_nonce = int(time.time() * 1000)

        try:
            if task.platform == "asterdex":
                payload = AsterDexExchangeClient.build_leverage_payload(
                    user=task.wallet_address,
                    coin=task.coin,
                    leverage=target_leverage,
                )
            else:
                action = {
                    "type": "updateLeverage",
                    "asset": task.asset_index,
                    "isCross": task.is_cross,
                    "leverage": target_leverage,
                }
                payload = sign_order_action(
                    private_key=private_key,
                    action=action,
                    nonce=lev_nonce,
                    vault_address=None,
                    is_mainnet=self.is_mainnet,
                )
            response = await client.update_leverage(payload)

            if response.get("status") == "ok":
                self._leverage_cache[cache_key] = (target_leverage, task.is_cross)
                log.info(
                    "leverage_set",
                    terminal_id=task.terminal_id,
                    coin=task.coin,
                    leverage=target_leverage,
                    is_cross=task.is_cross,
                )
            else:
                # Биржа отклонила — сбрасываем кэш, чтобы следующая
                # попытка не была пропущена как «уже установлено».
                self._leverage_cache.pop(cache_key, None)
                log.warning(
                    "leverage_set_rejected",
                    terminal_id=task.terminal_id,
                    coin=task.coin,
                    leverage=target_leverage,
                    is_cross=task.is_cross,
                    response=str(response),
                )
        except Exception as exc:  # noqa: BLE001 — non-fatal
            self._leverage_cache.pop(cache_key, None)
            log.warning(
                "leverage_set_error",
                terminal_id=task.terminal_id,
                coin=task.coin,
                error=str(exc),
            )

    # ------------------------------------------------------------------
    # Calculation helpers
    # ------------------------------------------------------------------

    def _calc_size(self, task: CopyTask) -> Decimal:
        """Return the position size, quantized to ``sz_decimals``."""
        if task.is_close and task.close_size is not None:
            return Decimal(task.close_size)

        master_size = Decimal(task.master_size)
        size = master_size * Decimal(task.ratio)

        quantize = Decimal(10) ** -task.sz_decimals
        return size.quantize(quantize, rounding=ROUND_DOWN)

    def _calc_required_margin(self, task: CopyTask) -> Decimal:
        """Notional / leverage with a 10% safety buffer."""
        master_price = Decimal(task.master_price)
        size = self._calc_size(task)
        if task.leverage <= 0:
            return Decimal("0")
        return (size * master_price / Decimal(task.leverage)) * Decimal("1.1")

    def _calc_order(self, task: CopyTask) -> tuple[Decimal, Decimal]:
        """Return ``(size, price)`` ready to submit to Hyperliquid."""
        size = self._calc_size(task)

        if task.task_type == "limit":
            return size, Decimal(task.limit_px or "0")

        if task.task_type == "trigger":
            return size, Decimal(task.trigger_px or "0")

        # market: IOC with slippage
        master_price = Decimal(task.master_price)
        slippage = Decimal(self.slippage_bps) / Decimal("10000")
        if task.side == "B":
            price = master_price * (Decimal("1") + slippage)
        else:
            price = master_price * (Decimal("1") - slippage)
        price = price.quantize(Decimal("1"), rounding=ROUND_DOWN)
        return size, price

    def _build_action(
        self,
        task: CopyTask,
        size: Decimal,
        price: Decimal,
    ) -> dict[str, Any]:
        """Build the Hyperliquid order action for ``task``."""
        if task.task_type == "limit":
            return {
                "type": "order",
                "orders": [
                    {
                        "a": task.asset_index,
                        "b": task.side == "B",
                        "p": self.format_price(price),
                        "s": self.format_size(size),
                        "r": task.reduce_only,
                        "t": {"limit": {"tif": "Gtc"}},
                    }
                ],
                "grouping": "na",
            }

        if task.task_type == "trigger":
            # p (limitPx) must equal triggerPx — matches HL Python SDK.
            # A slippage-adjusted p changes the msgpack action hash, causing
            # signature verification to recover the wrong address.
            trigger_px_str = self.format_price(Decimal(task.trigger_px or "0"))
            return {
                "type": "order",
                "orders": [
                    {
                        "a": task.asset_index,
                        "b": task.side == "B",
                        "p": trigger_px_str,
                        "s": self.format_size(size),
                        "r": task.reduce_only,
                        "t": {
                            "trigger": {
                                "isMarket": True,
                                "triggerPx": trigger_px_str,
                                "tpsl": task.tpsl,
                            }
                        },
                    }
                ],
                "grouping": "positionTpsl",
            }

        # market (IOC)
        return {
            "type": "order",
            "orders": [
                {
                    "a": task.asset_index,
                    "b": task.side == "B",
                    "p": self.format_price(price),
                    "s": self.format_size(size),
                    "r": task.reduce_only,
                    "t": {"limit": {"tif": "Ioc"}},
                }
            ],
            "grouping": "na",
        }

    def _build_asterdex_order_payload(
        self,
        task: CopyTask,
        size: Decimal,
        price: Decimal,
    ) -> dict[str, Any]:
        """Map a CopyTask to an AsterDex order payload dict."""
        if task.task_type == "limit":
            return AsterDexExchangeClient.build_order_payload(
                user=task.wallet_address,
                coin=task.coin,
                side=task.side,
                size=self.format_size(size),
                price=self.format_price(price),
                order_type="LIMIT",
                time_in_force="GTC",
                reduce_only=task.reduce_only,
            )
        if task.task_type == "trigger":
            # TP → TAKE_PROFIT_MARKET, SL → STOP_MARKET
            aster_type = "TAKE_PROFIT_MARKET" if task.tpsl == "tp" else "STOP_MARKET"
            return AsterDexExchangeClient.build_order_payload(
                user=task.wallet_address,
                coin=task.coin,
                side=task.side,
                size=self.format_size(size),
                price=self.format_price(price),
                order_type=aster_type,
                reduce_only=True,
                stop_price=self.format_price(Decimal(task.trigger_px or "0")),
            )
        # market (IOC)
        return AsterDexExchangeClient.build_order_payload(
            user=task.wallet_address,
            coin=task.coin,
            side=task.side,
            size=self.format_size(size),
            price=self.format_price(price),
            order_type="MARKET",
            reduce_only=task.reduce_only,
        )

    # ------------------------------------------------------------------
    # Response handling
    # ------------------------------------------------------------------

    async def _parse_response(
        self,
        task: CopyTask,
        response: dict[str, Any],
        size: Decimal,
        price: Decimal,
        start_ms: int,
        client: ExchangeClient,
    ) -> CopyResult:
        """Convert the raw ``/exchange`` response into a :class:`CopyResult`."""
        latency = self._now_ms() - start_ms

        if response.get("status") != "ok":
            return self._failed_result(
                task,
                start_ms,
                error_code="api_error",
                error_message=str(response),
            )

        statuses = (
            response.get("response", {}).get("data", {}).get("statuses", [])
        )
        if not statuses:
            return self._failed_result(
                task,
                start_ms,
                error_code="empty_response",
                error_message="no statuses in response",
            )

        status_data = statuses[0]

        # Trigger orders accepted by the engine — no oid in /exchange response.
        # Matches shape: {"statuses": ["waitingForTrigger"]}
        if status_data == "waitingForTrigger" or (
                isinstance(status_data, dict) and "waitingForTrigger" in status_data
        ):
            # Defensive: if HL ever switches to a dict form, grab the oid
            trigger_px = task.trigger_px or "0"
            oid: int | None = None
            if isinstance(status_data, dict):
                inner = status_data.get("waitingForTrigger") or {}
                if isinstance(inner, dict):
                    oid = inner.get("oid")

            if oid is None:
                oid = await self._resolve_trigger_oid(task, trigger_px, client)

            return CopyResult(
                master_id=task.master_id,
                master_order_id=task.master_order_id,
                terminal_id=task.terminal_id,
                task_type=task.task_type,
                master_oid=task.master_oid,
                status="placed",
                coin=task.coin,
                side=task.side,
                direction=task.direction,
                size=str(size),
                master_price=task.master_price,
                leverage=task.leverage,
                hl_order_id=oid,
                tpsl=task.tpsl,
                reduce_only=task.reduce_only,
                latency_ms=latency,
            )

        # Filled
        if isinstance(status_data, dict) and "filled" in status_data:
            filled = status_data["filled"]
            filled_price = Decimal(filled["avgPx"])
            filled_size = Decimal(filled["totalSz"])
            master_price = Decimal(task.master_price) if task.master_price != "0" else filled_price

            slippage_bps = (
                float((filled_price - master_price).copy_abs() / master_price * 10000)
                if master_price > 0
                else 0.0
            )

            return CopyResult(
                master_id=task.master_id,
                master_order_id=task.master_order_id,
                terminal_id=task.terminal_id,
                task_type=task.task_type,
                master_oid=task.master_oid,
                status="filled",
                coin=task.coin,
                side=task.side,
                direction=task.direction,
                size=str(size),
                filled_size=str(filled_size),
                price=str(filled_price),
                master_price=task.master_price,
                leverage=task.leverage,
                slippage_bps=slippage_bps,
                hl_order_id=filled.get("oid"),
                # fee/closed_pnl are absent from /exchange response; backfilled
                # by FillEnricher via userFillsByTime after the order lands.
                wallet_address=task.wallet_address,
                agent_address=task.agent_address,
                agent_key_encrypted=task.agent_key_encrypted,
                platform=task.platform,
                platform_config=task.platform_config,
                start_time_ms=start_ms,
                latency_ms=latency,
            )

        # Resting — expected for GTC limit/trigger, unexpected for IOC
        if isinstance(status_data, dict) and "resting" in status_data:
            resting_oid = status_data["resting"].get("oid")

            return CopyResult(
                master_id=task.master_id,
                master_order_id=task.master_order_id,
                terminal_id=task.terminal_id,
                task_type=task.task_type,
                master_oid=task.master_oid,
                status="placed",
                coin=task.coin,
                side=task.side,
                direction=task.direction,
                size=str(size),
                master_price=task.master_price,
                leverage=task.leverage,
                hl_order_id=resting_oid,
                tpsl=task.tpsl,
                reduce_only=task.reduce_only,
                latency_ms=latency,
            )

        # Any other status (including {"error": "..."}) is a rejection
        return self._failed_result(
            task,
            start_ms,
            error_code="order_rejected",
            error_message=str(status_data),
        )

    # ------------------------------------------------------------------
    # Live margin helpers
    # ------------------------------------------------------------------

    async def _fetch_live_available_margin(self, task: CopyTask) -> Decimal | None:
        """Fetch available margin directly from the exchange.

        Called only when the cached snapshot shows insufficient margin, to
        avoid false negatives caused by a stale Redis entry after a close.
        Returns None on any error so the caller can fall back to the snapshot.
        """
        try:
            private_key = decrypt_key(task.agent_key_encrypted, self.encryption_key)
            platform_config = dict(task.platform_config or {})
            if task.platform == "asterdex":
                platform_config["signer"] = task.agent_address
                platform_config["private_key"] = private_key
                platform_config["user"] = task.wallet_address
            client = self.exchange_pool.get(task.platform, platform_config)
            state = await client.get_clearinghouse_state(task.wallet_address)
            margin = state.get("marginSummary", {}) or {}
            balance = Decimal(str(margin.get("accountValue", "0")))
            margin_used = Decimal(str(margin.get("totalMarginUsed", "0")))
            if balance == 0:
                spot = await client.get_spot_balance(task.wallet_address)
                if spot:
                    balance = Decimal(str(spot))
            return balance - margin_used
        except Exception as exc:
            log.warning(
                "live_margin_check_error",
                terminal_id=task.terminal_id,
                coin=task.coin,
                error=str(exc),
            )
            return None

    # ------------------------------------------------------------------
    # Price-deviation check
    # ------------------------------------------------------------------

    async def _is_price_deviated(self, task: CopyTask, client: ExchangeClient) -> bool:
        """Return True when the current mid price is too far from master_price.

        Calls ``get_all_mids()`` on the exchange client.  If the endpoint is
        unavailable (returns ``{}``) we conservatively allow the order through.
        """
        try:
            mids = await client.get_all_mids()
            if not mids:
                return False
            raw = mids.get(task.coin)
            if not raw:
                return False
            current = Decimal(str(raw))
            master = Decimal(task.master_price)
            if master <= 0:
                return False
            deviation = (current - master).copy_abs() / master
            max_dev = Decimal(self.price_monitor_max_deviation_bps) / Decimal("10000")
            return deviation > max_dev
        except Exception as exc:
            log.warning(
                "price_deviation_check_error",
                terminal_id=task.terminal_id,
                coin=task.coin,
                error=str(exc),
            )
            return False

    def _price_pending_result(self, task: CopyTask, start_ms: int) -> CopyResult:
        latency = self._now_ms() - start_ms
        log.info(
            "task_price_pending",
            terminal_id=task.terminal_id,
            master_order_id=task.master_order_id,
            coin=task.coin,
            master_price=task.master_price,
        )
        return CopyResult(
            master_id=task.master_id,
            master_order_id=task.master_order_id,
            terminal_id=task.terminal_id,
            task_type=task.task_type,
            master_oid=task.master_oid,
            status="price_pending",
            coin=task.coin,
            side=task.side,
            direction=task.direction,
            master_price=task.master_price,
            error_code="price_deviation",
            error_message="price deviated beyond tolerance; deferred to price monitor",
            latency_ms=latency,
        )

    # ------------------------------------------------------------------
    # Result builders
    # ------------------------------------------------------------------

    def _skipped_result(
        self,
        task: CopyTask,
        start_ms: int,
        *,
        error_code: str,
        error_message: str,
    ) -> CopyResult:
        latency = self._now_ms() - start_ms
        log.warning(
            "task_skipped",
            terminal_id=task.terminal_id,
            master_order_id=task.master_order_id,
            error_code=error_code,
        )
        return CopyResult(
            master_id=task.master_id,
            master_order_id=task.master_order_id,
            terminal_id=task.terminal_id,
            task_type=task.task_type,
            master_oid=task.master_oid,
            status="skipped",
            coin=task.coin,
            side=task.side,
            direction=task.direction,
            master_price=task.master_price,
            error_code=error_code,
            error_message=error_message,
            latency_ms=latency,
        )

    def _failed_result(
        self,
        task: CopyTask,
        start_ms: int,
        *,
        error_code: str,
        error_message: str,
    ) -> CopyResult:
        latency = self._now_ms() - start_ms
        log.error(
            "task_failed",
            terminal_id=task.terminal_id,
            master_order_id=task.master_order_id,
            error_code=error_code,
            error=error_message,
        )
        return CopyResult(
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
            error_code=error_code,
            error_message=error_message,
            latency_ms=latency,
        )

    async def _resolve_trigger_oid(
            self,
            task: CopyTask,
            trigger_px: str,
            client: ExchangeClient,
    ) -> int | None:
        """Poll frontendOpenOrders to find the oid of a freshly-placed trigger.

        HL does not return an oid for trigger orders in the /exchange response
        (status is the bare string "waitingForTrigger"). We match on the combo
        (coin, side, isTrigger, triggerPx, reduceOnly) which is unique enough
        for a single follower wallet.

        Three attempts: immediate, +150 ms, +400 ms.  If all miss, we return
        None and the caller emits a warning — the cancel path will be a no-op
        for this follower if the master later cancels the order.
        """
        target_px = Decimal(trigger_px)

        for attempt, pre_delay in enumerate((0.0, 0.15, 0.40)):
            if pre_delay:
                await asyncio.sleep(pre_delay)
            try:
                orders = await client.get_frontend_open_orders(
                    task.wallet_address.lower()
                )
                for o in orders:
                    if not o.get("isTrigger"):
                        continue
                    if o.get("coin") != task.coin:
                        continue
                    if o.get("side") != task.side:
                        continue
                    if o.get("reduceOnly") != task.reduce_only:
                        continue
                    raw_px = o.get("triggerPx")
                    if raw_px is None:
                        continue
                    try:
                        if Decimal(str(raw_px)) != target_px:
                            continue
                    except Exception:
                        continue
                    oid = o.get("oid")
                    log.info(
                        "trigger_oid_resolved",
                        terminal_id=task.terminal_id,
                        coin=task.coin,
                        trigger_px=trigger_px,
                        oid=oid,
                        attempt=attempt,
                    )
                    return oid
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "trigger_oid_resolve_error",
                    terminal_id=task.terminal_id,
                    coin=task.coin,
                    attempt=attempt,
                    error=str(exc),
                )

        log.warning(
            "trigger_oid_not_found",
            terminal_id=task.terminal_id,
            coin=task.coin,
            trigger_px=trigger_px,
            wallet=task.wallet_address,
        )
        return None

    @staticmethod
    def _now_ms() -> int:
        return time.perf_counter_ns() // 1_000_000

    @staticmethod
    def format_size(size: Decimal | str) -> str:
        d = Decimal(str(size))
        if d == d.to_integral_value():
            return f"{int(d)}"
        return f"{d.normalize():f}"

    @staticmethod
    def format_price(price: Decimal) -> str:
        """Normalise to string without trailing zeros."""
        return f"{price.normalize():f}"
