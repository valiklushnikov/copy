"""Drain the ``copy:results`` queue and persist outcomes to PostgreSQL.

Workers produce :class:`CopyResult` messages and LPUSH them onto
``copy:results``. :class:`ResultConsumer` runs as a coordinator-side
loop that:

1. Pops up to ``batch_size`` results in one pass (non-blocking).
2. Inserts a ``terminal_orders`` row for every result in a single
   session.
3. Updates the owning ``terminals`` rows: successful trades reset the
   error counter, failures increment ``error_count`` / set
   ``last_error*``. When ``error_count`` hits ``ERROR_BREAKER_LIMIT``
   the terminal is flipped to ``status="error"`` (circuit breaker).

Any failure in the DB write rolls the whole batch back — the results
stay in memory inside ``_consume_batch`` for this iteration but are
lost on retry; future work may move them to a dead-letter queue.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import orjson
import structlog
from sqlalchemy.ext.asyncio import async_sessionmaker

from sqlalchemy import select, update

from src.common.exchange.pool import ExchangeClientPool
from src.common.models import MasterOrder, Terminal, TerminalOrder
from src.common.schemas import (
    CopyResult,
    FillEnrichTask,
    enrich_task_to_bytes,
    result_from_bytes,
)

log = structlog.get_logger(__name__)

RESULT_QUEUE = "copy:results"
FILL_ENRICH_QUEUE = "copy:fills:pending"
ERROR_BREAKER_LIMIT = 10  # consecutive failures → terminal.status = "error"
IDLE_SLEEP_S = 0.1
ERROR_BACKOFF_S = 1
_FILL_ENRICH_INITIAL_DELAY_MS = 2_000  # first attempt 2 s after fill
_ORDER_MAP_TTL = 60 * 60 * 24 * 7  # 7 days
_ORDER_META_KEY = "master:{master_id}:order_meta:{master_oid}"
_REV_ORDER_MAP_KEY = "master:{master_id}:rev_order_map:{terminal_id}"
_FOLLOWERS_PREFIX = "followers:master:"
_TRADE_ID_KEY = "master_trade:{master_id}:{coin}:{side}"


def _trade_side_for_result(result: CopyResult) -> str:
    """Derive trade side from a trigger/limit CopyResult.

    Trigger orders are always reduce_only:
      sell (A) closes a long → "long"
      buy  (B) closes a short → "short"
    Limit orders: buy opens long, sell opens short.
    """
    if result.task_type == "trigger":
        return "long" if result.side == "A" else "short"
    return "long" if result.side == "B" else "short"


def _decimal(value: str | None) -> Decimal | None:
    return Decimal(value) if value is not None else None


def _is_position_already_closed(result: CopyResult) -> bool:
    """True when the exchange rejects a reduce-only order because the terminal
    has no open position.

    This happens when the terminal manually closed its position on the exchange
    before the master closed — the reduce-only close command arrives, but there
    is nothing to reduce.  The state is already correct (both sides have no
    position), so this must NOT count as an operational error.
    """
    if result.error_code != "order_rejected":
        return False
    msg = (result.error_message or "").lower()
    return "reduce only" in msg and ("increase position" in msg or "asset=0" in msg)


class ResultConsumer:
    """Background loop that drains ``copy:results`` into PostgreSQL."""

    def __init__(
        self,
        redis_client: Any,
        session_factory: async_sessionmaker,
        exchange_pool: ExchangeClientPool | None = None,
        batch_size: int = 500,
    ) -> None:
        self.redis = redis_client
        self.session_factory = session_factory
        self.exchange_pool = exchange_pool
        self.batch_size = batch_size
        self.running = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Run the consume loop forever."""
        self.running = True
        log.info("result_consumer_starting", batch_size=self.batch_size)
        while self.running:
            try:
                await self._consume_batch()
            except Exception as exc:  # noqa: BLE001 — never let the loop die
                log.error("consume_error", error=str(exc))
                await asyncio.sleep(ERROR_BACKOFF_S)

    async def stop(self) -> None:
        self.running = False

    # ------------------------------------------------------------------
    # Batch pipeline
    # ------------------------------------------------------------------

    async def _consume_batch(self) -> None:
        """Fetch + insert + update one batch."""
        results = await self._fetch_results(self.batch_size)
        if not results:
            await asyncio.sleep(IDLE_SLEEP_S)
            return

        log.info("batch_fetched", count=len(results))

        order_results = [r for r in results if r.task_type != "market"]
        # price_pending tasks are deferred — skip DB write and error tracking
        market_results = [
            r for r in results
            if r.task_type == "market" and r.status != "price_pending"
        ]

        # Обновляем Redis-маппинги (не требуют DB-сессии)
        for result in order_results:
            await self._handle_order_result(result)

        # DB-сессия нужна всегда: либо есть market-ордера, либо нужен
        # error-tracking для trigger/cancel фейлов, либо и то и другое.
        async with self.session_factory() as session:
            try:
                rows: list[TerminalOrder] = []

                # ── Resolve trade_ids for market fills via DB bulk-select ──
                market_trade_ids: dict[int, int | None] = {}
                if market_results:
                    mo_ids = [
                        r.master_order_id for r in market_results
                        if r.master_order_id is not None
                    ]
                    if mo_ids:
                        mo_rows = (await session.execute(
                            select(MasterOrder.id, MasterOrder.trade_id).where(
                                MasterOrder.id.in_(mo_ids)
                            )
                        )).all()
                        market_trade_ids = {row[0]: row[1] for row in mo_rows}

                market_rows: list[TerminalOrder] = []
                if market_results:
                    market_rows = [
                        self._build_terminal_order(
                            r, market_trade_ids.get(r.master_order_id)
                        )
                        for r in market_results
                    ]
                    rows.extend(market_rows)

                # ── Resolve trade_ids for trigger/limit via Redis pipeline ──
                trigger_rows_src = [
                    r for r in order_results
                    if r.task_type in ("trigger", "limit", "cancel")
                       and r.status in ("placed", "filled", "failed")
                ]
                order_trade_ids: dict[int, int | None] = {}
                if trigger_rows_src:
                    pipe = self.redis.pipeline()
                    for r in trigger_rows_src:
                        if r.master_id is not None:
                            key = _TRADE_ID_KEY.format(
                                master_id=r.master_id,
                                coin=r.coin,
                                side=_trade_side_for_result(r),
                            )
                            pipe.get(key)
                        else:
                            pipe.get("__none__")
                    redis_vals = await pipe.execute()
                    for idx, r in enumerate(trigger_rows_src):
                        raw = redis_vals[idx]
                        if raw:
                            order_trade_ids[id(r)] = int(
                                raw.decode() if isinstance(raw, bytes) else raw
                            )
                        else:
                            order_trade_ids[id(r)] = None

                # ── Resolve DB master_order_id for all limit order results ──
                # CopyTask.master_order_id for limit tasks is the exchange OID,
                # not the DB PK.  We resolve it for ALL statuses (placed, filled,
                # failed) so that every terminal's TerminalOrder is linked to the
                # MasterOrder and counted in the feed's copies_total.
                limit_mo_id_map: dict[tuple[int, int], int] = {}
                limit_results = [
                    r for r in trigger_rows_src
                    if r.task_type == "limit"
                    and r.master_id is not None
                    and r.master_order_id is not None
                ]
                if limit_results:
                    from sqlalchemy import and_, or_
                    unique_keys = list({(r.master_id, r.master_order_id) for r in limit_results})
                    mo_lookup = (await session.execute(
                        select(MasterOrder.id, MasterOrder.master_id, MasterOrder.oid).where(
                            or_(*[
                                and_(
                                    MasterOrder.master_id == mid,
                                    MasterOrder.oid == oid,
                                )
                                for mid, oid in unique_keys
                            ])
                        )
                    )).all()
                    limit_mo_id_map = {(row.master_id, row.oid): row.id for row in mo_lookup}

                rows.extend(
                    self._build_order_terminal_row(
                        r,
                        order_trade_ids.get(id(r)),
                        limit_mo_id_map.get((r.master_id, r.master_order_id))
                        if r.task_type == "limit" and r.master_id is not None
                        else None,
                    )
                    for r in trigger_rows_src
                )
                trigger_rows = trigger_rows_src

                if rows:
                    session.add_all(rows)

                # Error-tracking применяется ко всем результатам — всегда
                updates = self._aggregate_terminal_updates(results)
                if updates:
                    await self._apply_terminal_updates(session, updates)

                await session.commit()
                log.info(
                    "batch_saved",
                    market=len(market_results),
                    order=len(trigger_rows),
                )
            except Exception as exc:
                await session.rollback()
                log.error("batch_save_error", error=str(exc))
                raise

        # После commit — пушим задачи на обогащение fee/closed_pnl.
        # Делаем через pipeline чтобы не тратить round-trip на каждый ордер.
        enrich_tasks = []
        now_ms = int(time.time() * 1000)
        for result, row in zip(market_results, market_rows):
            if (
                result.status == "filled"
                and result.hl_order_id is not None
                and result.wallet_address is not None
                and result.start_time_ms is not None
            ):
                enrich_tasks.append(FillEnrichTask(
                    terminal_order_id=row.id,
                    wallet_address=result.wallet_address,
                    agent_address=result.agent_address or "",
                    agent_key_encrypted=result.agent_key_encrypted or "",
                    platform=result.platform,
                    platform_config=result.platform_config,
                    hl_order_id=result.hl_order_id,
                    coin=result.coin,
                    start_time_ms=result.start_time_ms,
                    attempt=0,
                    next_try_ms=now_ms + _FILL_ENRICH_INITIAL_DELAY_MS,
                ))
        if enrich_tasks:
            pipe = self.redis.pipeline()
            for t in enrich_tasks:
                pipe.lpush(FILL_ENRICH_QUEUE, enrich_task_to_bytes(t))
            await pipe.execute()
            log.info("fill_enrich_queued", count=len(enrich_tasks))

        # После commit — немедленно обновляем кэш баланса для
        # терминалов, у которых прошёл filled-результат.
        # Это гарантирует, что следующий market-open увидит
        # актуальный margin_used без ожидания BalancePoller.
        filled_results = [r for r in market_results if r.status == "filled"]
        if filled_results and self.exchange_pool is not None:
            # Дедупликація по terminal_id — один запит на термінал,
            # навіть якщо в батчі кілька його ордерів.
            seen: set[int] = set()
            refresh_tasks = []
            for r in filled_results:
                if r.terminal_id not in seen and r.master_id is not None:
                    seen.add(r.terminal_id)
                    refresh_tasks.append(
                        self._refresh_follower_balance(r.master_id, r.terminal_id)
                    )
            if refresh_tasks:
                await asyncio.gather(*refresh_tasks, return_exceptions=True)

    # ------------------------------------------------------------------
    # Balance cache refresh
    # ------------------------------------------------------------------

    async def _refresh_follower_balance(
            self,
            master_id: int,
            terminal_id: int,
    ) -> None:
        """Re-fetch clearinghouse state and patch the Redis follower entry.

        Called immediately after a filled market result so that the next
        margin pre-check in TaskExecutor sees the current balance/margin_used
        instead of the BalancePoller snapshot (which may be up to
        BALANCE_POLL_INTERVAL seconds stale).
        """
        assert self.exchange_pool is not None

        followers_key = f"{_FOLLOWERS_PREFIX}{master_id}"
        raw = await self.redis.hget(followers_key, str(terminal_id))
        if not raw:
            log.warning(
                "balance_refresh_follower_missing",
                master_id=master_id,
                terminal_id=terminal_id,
            )
            return

        try:
            follower: dict = orjson.loads(raw)
        except Exception as exc:
            log.error(
                "balance_refresh_parse_error",
                terminal_id=terminal_id,
                error=str(exc),
            )
            return

        wallet_address: str | None = follower.get("wallet_address")
        if not wallet_address:
            return

        platform = follower.get("platform", "hyperliquid")
        platform_config = follower.get("platform_config") or {}
        client = self.exchange_pool.get(platform, platform_config)

        try:
            state = await client.get_clearinghouse_state(wallet_address)
        except Exception as exc:
            log.warning(
                "balance_refresh_fetch_error",
                terminal_id=terminal_id,
                wallet=wallet_address,
                platform=platform,
                error=str(exc),
            )
            return

        margin_summary = state.get("marginSummary") or {}
        try:
            account_value = Decimal(str(margin_summary.get("accountValue", "0")))
            total_margin_used = Decimal(
                str(margin_summary.get("totalMarginUsed", "0"))
            )
        except Exception as exc:
            log.warning(
                "balance_refresh_parse_value_error",
                terminal_id=terminal_id,
                error=str(exc),
            )
            return

        if account_value == 0:
            spot = await client.get_spot_balance(wallet_address)
            if spot:
                account_value = Decimal(str(spot))

        follower["balance"] = str(account_value)
        follower["margin_used"] = str(total_margin_used)

        position_sizes: dict[str, str] = {}
        for pos_entry in state.get("assetPositions") or []:
            position = pos_entry.get("position") or {}
            coin = position.get("coin")
            szi = position.get("szi")  # signed: positive=long, negative=short
            if coin and szi is not None:
                try:
                    if Decimal(str(szi)).copy_abs() > 0:
                        position_sizes[coin] = str(szi)  # keep sign for hedge-mode detection
                except Exception:
                    pass
        follower["position_sizes"] = position_sizes

        try:
            await self.redis.hset(
                followers_key,
                str(terminal_id),
                orjson.dumps(follower),
            )
            log.info(
                "follower_balance_refreshed",
                terminal_id=terminal_id,
                master_id=master_id,
                platform=platform,
                balance=str(account_value),
                margin_used=str(total_margin_used),
                open_positions=len(position_sizes),
            )
        except Exception as exc:
            log.error(
                "balance_refresh_write_error",
                terminal_id=terminal_id,
                error=str(exc),
            )

        async with self.session_factory() as db_session:
            try:
                now = datetime.now(timezone.utc)
                await db_session.execute(
                    update(Terminal)
                    .where(Terminal.id == terminal_id)
                    .values(
                        balance=account_value,
                        margin_used=total_margin_used,
                        last_balance_update=now,
                    )
                )
                await db_session.commit()
            except Exception as exc:
                await db_session.rollback()
                log.error(
                    "balance_refresh_db_error",
                    terminal_id=terminal_id,
                    error=str(exc),
                )

    async def _handle_order_result(self, result: CopyResult) -> None:
        """Update Redis order map for limit/trigger placements and cancels."""
        if result.task_type in ("limit", "trigger"):
            if (
                    result.status == "placed"
                    and result.hl_order_id is not None
                    and result.master_id is not None
                    and result.master_oid is not None
            ):
                key = f"master:{result.master_id}:order_map:{result.master_oid}"
                rev_key = _REV_ORDER_MAP_KEY.format(
                    master_id=result.master_id, terminal_id=result.terminal_id
                )
                meta_key = _ORDER_META_KEY.format(
                    master_id=result.master_id, master_oid=result.master_oid
                )
                if result.task_type == "trigger":
                    _pos_side = "long" if result.side == "A" else "short"
                else:
                    _pos_side = "long" if "Long" in (result.direction or "") else "short"
                pipe = self.redis.pipeline()
                pipe.hset(key, str(result.terminal_id), str(result.hl_order_id))
                pipe.expire(key, _ORDER_MAP_TTL)
                pipe.hset(
                    meta_key,
                    str(result.terminal_id),
                    orjson.dumps({
                        "follower_oid": result.hl_order_id,
                        "coin": result.coin,
                        "side": result.side,
                        "position_side": _pos_side,
                        "tpsl": result.tpsl,
                        "is_reduce_only": result.reduce_only,
                        "price": result.master_price,
                        "stored_at": int(time.time()),
                    }),
                )
                pipe.expire(meta_key, _ORDER_MAP_TTL)
                # Reverse index: follower_oid → master_oid (O(1) lookup for fill_watcher)
                pipe.hset(rev_key, str(result.hl_order_id), str(result.master_oid))
                pipe.expire(rev_key, _ORDER_MAP_TTL)
                await pipe.execute()

                log.info(
                    "order_map_stored",
                    master_id=result.master_id,
                    master_oid=result.master_oid,
                    terminal_id=result.terminal_id,
                    follower_oid=result.hl_order_id,
                    tpsl=result.tpsl,
                )
            elif result.status == "failed":
                log.warning(
                    "trigger_placement_failed",
                    terminal_id=result.terminal_id,
                    master_oid=result.master_oid,
                    error_code=result.error_code,
                )

        elif result.task_type == "cancel":
            if result.master_id is None or result.master_oid is None:
                return

            key = f"master:{result.master_id}:order_map:{result.master_oid}"
            meta_key = _ORDER_META_KEY.format(
                master_id=result.master_id, master_oid=result.master_oid
            )

            if result.status == "filled":
                # Read follower_oid BEFORE deleting so we can clean the rev index.
                foid_raw = await self.redis.hget(key, str(result.terminal_id))
                pipe = self.redis.pipeline()
                pipe.hdel(key, str(result.terminal_id))
                pipe.hdel(meta_key, str(result.terminal_id))
                if foid_raw:
                    try:
                        foid = int(
                            foid_raw.decode() if isinstance(foid_raw, bytes) else foid_raw
                        )
                        rev_key = _REV_ORDER_MAP_KEY.format(
                            master_id=result.master_id, terminal_id=result.terminal_id
                        )
                        pipe.hdel(rev_key, str(foid))
                    except (ValueError, TypeError):
                        pass
                await pipe.execute()
                log.info(
                    "order_map_removed",
                    master_id=result.master_id,
                    master_oid=result.master_oid,
                    terminal_id=result.terminal_id,
                )
            elif result.status == "skipped" and result.error_code == "no_follower_oid":
                # Триггер был размещён, но oid не удалось зарезолвить —
                # пробуем найти ордер на бирже по маппингу в обратном направлении.
                # Маппинг не удаляем: следующая попытка отмены через
                # generate_cancel завершится no_follower_oid снова, что
                # корректнее чем тихо потерять маппинг.
                log.warning(
                    "cancel_skipped_no_oid",
                    terminal_id=result.terminal_id,
                    master_oid=result.master_oid,
                )
            elif result.status == "failed":
                # cancel_failed или unexpected_error — маппинг сохраняем,
                # чтобы следующий сигнал отмены от мастера мог повторить попытку.
                log.error(
                    "cancel_failed",
                    terminal_id=result.terminal_id,
                    master_oid=result.master_oid,
                    error_code=result.error_code,
                )

    # ------------------------------------------------------------------
    # Building / aggregating
    # ------------------------------------------------------------------

    def _build_order_terminal_row(
        self, result: CopyResult, trade_id: int | None, master_order_db_id: int | None = None
    ) -> TerminalOrder:
        """Slim DB row for trigger/limit/cancel results (нет filled_size/fee)."""
        return TerminalOrder(
            master_order_id=master_order_db_id,
            terminal_id=result.terminal_id,
            status=result.status,
            coin=result.coin,
            side=result.side,
            direction=result.direction,
            size=_decimal(result.size),
            master_price=_decimal(result.master_price),
            leverage=result.leverage,
            hl_order_id=result.hl_order_id,
            error_code=result.error_code,
            error_message=result.error_message,
            latency_ms=result.latency_ms,
            trade_id=trade_id,
        )

    def _build_terminal_order(
        self, result: CopyResult, trade_id: int | None
    ) -> TerminalOrder:
        """Convert a :class:`CopyResult` into a :class:`TerminalOrder` row."""
        return TerminalOrder(
            master_order_id=result.master_order_id,
            terminal_id=result.terminal_id,
            status=result.status,
            coin=result.coin,
            side=result.side,
            direction=result.direction,
            size=_decimal(result.size),
            filled_size=_decimal(result.filled_size),
            price=_decimal(result.price),
            master_price=_decimal(result.master_price),
            leverage=result.leverage,
            slippage_bps=(
                Decimal(str(result.slippage_bps))
                if result.slippage_bps is not None
                else None
            ),
            fee=_decimal(result.fee) or Decimal("0"),
            closed_pnl=_decimal(result.closed_pnl),
            hl_order_id=result.hl_order_id,
            hash=result.hash,
            error_code=result.error_code,
            error_message=result.error_message,
            latency_ms=result.latency_ms,
            trade_id=trade_id,
        )

    @staticmethod
    def _aggregate_terminal_updates(
        results: list[CopyResult],
    ) -> dict[int, dict[str, Any]]:
        """Fold a batch of results into per-terminal update instructions.

        Each entry has:
          * ``error_reset`` — True if any result was ``"filled"``
          * ``errors`` — list of (error_code, error_message) for failures
        """
        updates: dict[int, dict[str, Any]] = {}
        for result in results:
            if result.status == "price_pending":
                continue  # task is deferred, not a real failure
            tid = result.terminal_id
            slot = updates.setdefault(
                tid, {"error_reset": False, "errors": []}
            )
            if result.status == "filled":
                slot["error_reset"] = True
            elif result.status == "skipped":
                # A skipped result means the pre-checks worked (zero size,
                # insufficient margin, etc.) — the terminal is healthy, just
                # can't execute right now.  Reset the error streak so
                # temporarily-empty terminals don't trip the circuit breaker.
                slot["error_reset"] = True
            elif result.status == "failed":
                if _is_position_already_closed(result):
                    # Terminal had no position — reduce-only close is a no-op.
                    # Both sides are now flat: don't penalise the terminal's
                    # error streak. The TerminalOrder row is still written for
                    # historical visibility.
                    log.warning(
                        "reduce_only_on_empty_position_ignored",
                        terminal_id=tid,
                        coin=result.coin,
                        direction=result.direction,
                        error_message=result.error_message,
                    )
                else:
                    slot["errors"].append(
                        (result.error_code, result.error_message)
                    )
        return updates

    async def _apply_terminal_updates(
        self,
        session: Any,
        updates: dict[int, dict[str, Any]],
    ) -> None:
        """Apply aggregated updates to the ``terminals`` table in-session."""
        for terminal_id, updates_for_terminal in updates.items():
            terminal: Terminal | None = await session.get(Terminal, terminal_id)
            if terminal is None:
                log.warning(
                    "terminal_update_missing",
                    terminal_id=terminal_id,
                )
                continue

            if updates_for_terminal["error_reset"]:
                # A successful trade resets the consecutive-failure streak.
                terminal.error_count = 0
                terminal.last_error = None
                terminal.last_error_at = None

            for error_code, error_message in updates_for_terminal["errors"]:
                terminal.error_count += 1
                terminal.last_error = f"{error_code}: {error_message}"
                terminal.last_error_at = datetime.now(timezone.utc)

                if terminal.error_count >= ERROR_BREAKER_LIMIT:
                    terminal.status = "error"
                    log.warning(
                        "terminal_circuit_break",
                        terminal_id=terminal_id,
                        error_count=terminal.error_count,
                    )

    # ------------------------------------------------------------------
    # Redis queue read
    # ------------------------------------------------------------------

    async def _fetch_results(self, max_count: int) -> list[CopyResult]:
        """Non-blocking RPOP of up to ``max_count`` results."""
        results: list[CopyResult] = []
        for _ in range(max_count):
            raw = await self.redis.rpop(RESULT_QUEUE)
            if raw is None:
                break
            try:
                results.append(result_from_bytes(raw))
            except Exception as exc:  # noqa: BLE001 — one bad blob must not stop the batch
                log.error("result_parse_error", error=str(exc))
        return results
