"""Fan out a master fill into per-terminal :class:`CopyTask` jobs.

The coordinator keeps hot caches in Redis:

* ``followers:master:<master_id>`` — HASH of ``terminal_id → follower_json``
  (one entry per active follower subscribing to this master).
* ``meta:<coin>`` — JSON blob with ``asset_index``, ``sz_decimals``,
  ``max_leverage`` for one perp asset.

:class:`TaskGenerator.generate` reads both, allocates a fresh nonce for
every follower's agent wallet in one Redis round-trip
(via :class:`~src.coordinator.nonce_manager.NonceManager.get_nonces_batch`),
builds one :class:`CopyTask` per follower, and pushes the batch onto
the appropriate queue (``copy:tasks:urgent`` for closes,
``copy:tasks`` for opens) in a single pipelined ``LPUSH``.
"""

from __future__ import annotations

from typing import Any

import orjson
import structlog
from datetime import datetime, timezone

from decimal import Decimal

from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy import update, and_
from sqlalchemy.dialects.postgresql import JSONB
from src.common.schemas import CopyTask, HyperliquidFill, task_to_bytes
from src.coordinator.nonce_manager import NonceManager
from src.common.models import TerminalDesync

log = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Redis key layout
# ---------------------------------------------------------------------------

FOLLOWERS_PREFIX = "followers:master:"
META_PREFIX = "meta:"
TASK_QUEUE = "copy:tasks"
URGENT_QUEUE = "copy:tasks:urgent"
BLOCKED_COMMANDS_KEY = "blocked_commands_log"
BLOCKED_COMMANDS_MAX = 500


def followers_key(master_id: int) -> str:
    return f"{FOLLOWERS_PREFIX}{master_id}"


def meta_key(coin: str) -> str:
    return f"{META_PREFIX}{coin}"


# ---------------------------------------------------------------------------
# Generator
# ---------------------------------------------------------------------------


class TaskGenerator:
    """Materialize master fills into worker-ready jobs."""

    def __init__(
            self,
            redis_client: Any,
            nonce_manager: NonceManager,
            session_factory: async_sessionmaker | None = None,
        ) -> None:
        self.redis = redis_client
        self.nonce_manager = nonce_manager
        self.session_factory = session_factory

    async def generate(
        self,
        master_id: int,
        fill: HyperliquidFill,
        master_order_id: int,
        leverage: int,
        is_cross: bool = True,
    ) -> int:
        """Fan ``fill`` out to every active follower of ``master_id``.

        Returns the number of tasks pushed to Redis.
        """
        # 1. Instrument metadata
        meta = await self._get_coin_meta(fill.coin)
        if meta is None:
            log.error("coin_meta_not_found", coin=fill.coin)
            return 0

        # 2. Follower cache
        followers = await self._get_followers(master_id)
        if not followers:
            log.info("no_followers", master_id=master_id)
            return 0

        # 2.5 Gate: drop followers with an active desync for this (coin, position_side).
        # Desynced state is unknown — sending more commands risks compounding the mismatch.
        position_side = "long" if "Long" in fill.dir else "short"
        followers = await self._filter_gated_followers(
            followers, master_id, fill.coin, position_side, command_type="fill"
        )
        if not followers:
            log.info(
                "all_followers_gated_by_desync",
                master_id=master_id,
                coin=fill.coin,
                position_side=position_side,
            )
            return 0

        # 3. Direction
        is_close = fill.dir.startswith("Close")

        # 4. Batch-allocate nonces for every follower's agent wallet
        agent_addresses = [f["agent_address"] for f in followers]
        nonces = await self.nonce_manager.get_nonces_batch(agent_addresses)

        # 5. Build one CopyTask per follower
        tasks: list[CopyTask] = []
        for follower in followers:
            close_size = (
                self._calc_close_size(fill, follower) if is_close else None
            )
            task = CopyTask(
                master_id=master_id,
                master_order_id=master_order_id,
                coin=fill.coin,
                side=fill.side,
                direction=fill.dir,
                master_price=fill.px,
                master_size=fill.sz,
                leverage=leverage,
                is_cross=is_cross,
                terminal_id=follower["terminal_id"],
                wallet_address=follower["wallet_address"],
                agent_address=follower["agent_address"],
                agent_key_encrypted=follower["agent_key_encrypted"],
                amount=follower["amount"],
                ratio=follower["ratio"],
                balance=follower["balance"],
                margin_used=follower["margin_used"],
                asset_index=meta["asset_index"],
                sz_decimals=meta["sz_decimals"],
                max_leverage=meta["max_leverage"],
                nonce=nonces[follower["agent_address"]],
                is_close=is_close,
                reduce_only=is_close,
                close_size=close_size,
                platform=follower.get("platform", "hyperliquid"),
                platform_config=follower.get("platform_config") or None,
            )
            tasks.append(task)

        # 6. Pipeline LPUSH — urgent queue for closes, regular for opens
        queue = URGENT_QUEUE if is_close else TASK_QUEUE
        pipe = self.redis.pipeline()
        for task in tasks:
            pipe.lpush(queue, task_to_bytes(task))
        await pipe.execute()

        log.info(
            "tasks_generated",
            master_id=master_id,
            coin=fill.coin,
            direction=fill.dir,
            count=len(tasks),
            queue="urgent" if is_close else "regular",
        )
        return len(tasks)

    # ------------------------------------------------------------------
    # Close sizing
    # ------------------------------------------------------------------

    def _calc_close_size(
        self, fill: HyperliquidFill, follower: dict[str, Any]
    ) -> str | None:
        """Proportional close size for a partial master close.

        If the master fill closed ``fill.sz`` out of an initial position
        of ``fill.start_position``, the follower closes the same fraction
        of its own ``position_size``.
        """
        try:
            start_pos = Decimal(fill.start_position)
        except (TypeError, ValueError):
            return None
        if start_pos == 0:
            return None

        # Closes can be signed — the ratio we care about is magnitudes.
        close_ratio = (Decimal(fill.sz) / start_pos).copy_abs()

        position_sizes = follower.get("position_sizes") or {}
        raw_pos = position_sizes.get(fill.coin, "0") or "0"
        follower_position = Decimal(str(raw_pos))
        if follower_position == 0:
            return None

        return str(follower_position.copy_abs() * close_ratio)

    # ------------------------------------------------------------------
    # Cache access
    # ------------------------------------------------------------------

    async def _get_followers(self, master_id: int) -> list[dict[str, Any]]:
        """Return all cached followers for ``master_id``."""
        raw = await self.redis.hgetall(followers_key(master_id))
        if not raw:
            return []

        followers: list[dict[str, Any]] = []
        for terminal_id_bytes, data_bytes in raw.items():
            try:
                follower = orjson.loads(data_bytes)
            except orjson.JSONDecodeError as exc:
                log.error(
                    "follower_parse_error",
                    terminal_id=terminal_id_bytes,
                    error=str(exc),
                )
                continue
            # Redis hash keys come back as bytes
            tid = (
                terminal_id_bytes.decode()
                if isinstance(terminal_id_bytes, (bytes, bytearray))
                else str(terminal_id_bytes)
            )
            follower["terminal_id"] = int(tid)
            followers.append(follower)
        return followers

    async def generate_order(self, master_id: int, order_info: dict[str, Any]) -> int:
        """Fan a limit or trigger order out to every active follower of ``master_id``."""
        coin = order_info["coin"]
        meta = await self._get_coin_meta(coin)
        if meta is None:
            log.error("coin_meta_not_found", coin=coin)
            return 0

        followers = await self._get_followers(master_id)
        if not followers:
            log.info("no_followers", master_id=master_id)
            return 0

        # Gate: skip followers with an active desync for this (coin, position_side).
        _side = order_info["side"]
        _is_tpsl = bool(order_info.get("tpsl"))
        _is_close = order_info.get("reduce_only", False) or _is_tpsl
        _dir = (
            ("Close Short" if _is_close else "Open Long")
            if _side == "B"
            else ("Close Long" if _is_close else "Open Short")
        )
        order_position_side = "long" if "Long" in _dir else "short"
        # TP/SL are reduce-only: if the follower has no position the exchange
        # rejects them anyway (harmless).  Blocking on missing_position would
        # prevent stops from being placed after the FAST sweep fires in the
        # brief race window between the follower's market fill and the next
        # position-cache refresh.  Only missing_order blocks TP/SL (a
        # cancelled entry limit signals an unknown state for that coin/side).
        skip_types = {"missing_position"} if _is_tpsl else set()
        followers = await self._filter_gated_followers(
            followers, master_id, coin, order_position_side,
            skip_desync_types=skip_types,
            command_type="order",
        )
        if not followers:
            log.info(
                "all_followers_gated_by_desync",
                master_id=master_id,
                coin=coin,
                position_side=order_position_side,
            )
            return 0

        agent_addresses = [f["agent_address"] for f in followers]
        nonces = await self.nonce_manager.get_nonces_batch(agent_addresses)

        order_type = order_info["order_type"]  # "limit" or "trigger"
        direction = order_info.get("tpsl") or order_type

        leverage = int(order_info.get("leverage") or 1)
        tasks: list[CopyTask] = []
        for follower in followers:
            task = CopyTask(
                master_id=master_id,
                master_order_id=order_info["oid"],
                task_type=order_type,
                coin=coin,
                side=order_info["side"],
                direction=direction,
                master_price=str(
                    order_info.get("limit_px") or order_info.get("trigger_px") or "0"
                ),
                master_size=str(order_info["size"]),
                leverage=leverage,
                is_cross=order_info.get("is_cross", True),
                terminal_id=follower["terminal_id"],
                wallet_address=follower["wallet_address"],
                agent_address=follower["agent_address"],
                agent_key_encrypted=follower["agent_key_encrypted"],
                amount=follower["amount"],
                ratio=follower["ratio"],
                balance=follower["balance"],
                margin_used=follower["margin_used"],
                asset_index=meta["asset_index"],
                sz_decimals=meta["sz_decimals"],
                max_leverage=meta["max_leverage"],
                nonce=nonces[follower["agent_address"]],
                limit_px=order_info.get("limit_px"),
                trigger_px=order_info.get("trigger_px"),
                trigger_condition=order_info.get("trigger_condition"),
                tpsl=order_info.get("tpsl"),
                master_oid=order_info["oid"],
                master_position_size=str(
                    order_info.get("master_position_size") or "0"
                ),
                reduce_only=order_info.get("reduce_only", False),
                platform=follower.get("platform", "hyperliquid"),
                platform_config=follower.get("platform_config") or None,
            )
            tasks.append(task)

        pipe = self.redis.pipeline()
        for task in tasks:
            pipe.lpush(URGENT_QUEUE, task_to_bytes(task))
        await pipe.execute()

        log.info(
            "order_tasks_generated",
            master_id=master_id,
            coin=coin,
            order_type=order_type,
            count=len(tasks),
        )
        return len(tasks)

    async def generate_cancel(self, master_id: int, order_info: dict[str, Any]) -> int:
        """Fan a cancel out to terminals that copied the given master order."""
        master_oid = order_info["oid"]
        coin = order_info["coin"]

        order_map_key = f"master:{master_id}:order_map:{master_oid}"
        raw_map = await self.redis.hgetall(order_map_key)
        if not raw_map:
            log.info("cancel_no_copies", master_id=master_id, master_oid=master_oid)
            await self._clear_fw_medium_entries_for_master_oid(
                master_id, master_oid, coin, order_info.get("side", "B")
            )
            return 0

        meta = await self._get_coin_meta(coin)
        if meta is None:
            return 0

        followers = await self._get_followers(master_id)
        followers_by_id = {f["terminal_id"]: f for f in followers}

        tasks: list[CopyTask] = []
        for terminal_id_raw, follower_oid_raw in raw_map.items():
            tid = int(
                terminal_id_raw.decode()
                if isinstance(terminal_id_raw, bytes)
                else terminal_id_raw
            )
            follower_oid = int(
                follower_oid_raw.decode()
                if isinstance(follower_oid_raw, bytes)
                else follower_oid_raw
            )

            # Skip if fill_watcher already pushed a cancel for this follower
            # order — avoids duplicate null-data records when the master's
            # order_canceled WS event arrives before result_consumer finishes.
            marker_key = f"fill_watcher_cancel:{master_id}:{tid}:{follower_oid}"
            if await self.redis.exists(marker_key):
                log.info(
                    "cancel_skip_watcher_handled",
                    master_id=master_id,
                    master_oid=master_oid,
                    terminal_id=tid,
                    follower_oid=follower_oid,
                )
                await self.redis.hdel(order_map_key, str(tid))
                continue

            follower = followers_by_id.get(tid)
            if follower is None:
                continue

            nonce = await self.nonce_manager.get_nonce(follower["agent_address"])
            task = CopyTask(
                master_id=master_id,
                master_order_id=master_oid,
                task_type="cancel",
                coin=coin,
                side=order_info.get("side", "B"),
                direction="cancel",
                master_price="0",
                master_size="0",
                leverage=1,
                terminal_id=follower["terminal_id"],
                wallet_address=follower["wallet_address"],
                agent_address=follower["agent_address"],
                agent_key_encrypted=follower["agent_key_encrypted"],
                amount=follower["amount"],
                ratio=follower["ratio"],
                balance=follower["balance"],
                margin_used=follower["margin_used"],
                asset_index=meta["asset_index"],
                sz_decimals=meta["sz_decimals"],
                max_leverage=meta["max_leverage"],
                nonce=nonce,
                master_oid=master_oid,
                follower_oid=follower_oid,
                platform=follower.get("platform", "hyperliquid"),
                platform_config=follower.get("platform_config") or None,
            )
            tasks.append(task)

        pipe = self.redis.pipeline()
        for task in tasks:
            pipe.lpush(URGENT_QUEUE, task_to_bytes(task))
            # Mark cancel as coordinator-initiated so fill_watcher does NOT
            # flag the resulting disappearance as a terminal-side manual
            # cancel (which would emit a missing_order desync).
            pipe.set(
                f"fill_watcher_cancel:{master_id}:{task.terminal_id}:{task.follower_oid}",
                "1",
                ex=300,
            )
        await pipe.execute()

        # ── очистить fill_watcher MEDIUM entries ──
        await self._clear_fw_medium_entries_for_master_oid(
            master_id, master_oid, coin, order_info.get("side", "B")
        )

        log.info(
            "cancel_tasks_generated",
            master_id=master_id,
            master_oid=master_oid,
            count=len(tasks),
        )
        return len(tasks)

    async def _filter_gated_followers(
        self,
        followers: list[dict[str, Any]],
        master_id: int,
        coin: str,
        position_side: str,
        *,
        skip_desync_types: set[str] | None = None,
        command_type: str = "fill",
    ) -> list[dict[str, Any]]:
        """Return only followers without an active desync for (coin, position_side).

        A single pipeline round-trip fetches all desync payloads; any follower
        whose payload contains a matching (coin, side) entry is excluded so
        desynced state is not compounded by additional commands.

        skip_desync_types — desync types to ignore when evaluating the gate.
        Used for TP/SL orders where missing_position is a transient race
        rather than an actionable block (the exchange rejects reduce-only
        orders with no position anyway).
        """
        if not followers:
            return followers
        pipe = self.redis.pipeline()
        for f in followers:
            pipe.get(f"desync:{f['terminal_id']}:{master_id}")
        raws = await pipe.execute()

        skip = skip_desync_types or set()
        allowed: list[dict[str, Any]] = []
        blocked_ids: list[int] = []
        for follower, raw in zip(followers, raws):
            if raw:
                try:
                    is_blocked = any(
                        d.get("coin") == coin
                        and d.get("side") == position_side
                        and d.get("type") not in skip
                        for d in orjson.loads(raw)
                    )
                    if is_blocked:
                        log.warning(
                            "task_blocked_by_desync",
                            master_id=master_id,
                            terminal_id=follower["terminal_id"],
                            coin=coin,
                            position_side=position_side,
                        )
                        blocked_ids.append(follower["terminal_id"])
                        continue
                except Exception:
                    pass
            allowed.append(follower)

        if blocked_ids:
            entry = orjson.dumps({
                "master_id": master_id,
                "coin": coin,
                "position_side": position_side,
                "command_type": command_type,
                "blocked_terminal_ids": blocked_ids,
                "blocked_at": datetime.now(timezone.utc).isoformat(),
            })
            log_pipe = self.redis.pipeline()
            log_pipe.lpush(BLOCKED_COMMANDS_KEY, entry)
            log_pipe.ltrim(BLOCKED_COMMANDS_KEY, 0, BLOCKED_COMMANDS_MAX - 1)
            await log_pipe.execute()

        return allowed

    async def _get_coin_meta(self, coin: str) -> dict[str, Any] | None:
        """Return the cached meta blob for ``coin`` (or ``None`` if missing)."""
        raw = await self.redis.get(meta_key(coin))
        if raw is None:
            return None
        try:
            return orjson.loads(raw)
        except orjson.JSONDecodeError as exc:
            log.error("meta_parse_error", coin=coin, error=str(exc))
            return None

    async def _clear_fw_medium_entries_for_master_oid(
            self,
            master_id: int,
            master_oid: int,
            coin: str,
            side: str,  # "B" or "A"
    ) -> None:
        """Remove fill_watcher MEDIUM slot entries that reference this master_oid.

        When the master cancels an order, any fill_watcher-owned missing_order
        entries for that master_oid are now stale — the order is intentionally
        gone. Without this cleanup the MEDIUM slot keeps the desync alive
        indefinitely because keep_order_map_for_medium_tier left order_map intact.

        Scans all follower MEDIUM slots for this master and removes entries
        where source=fill_watcher AND master_oid matches.
        """
        _DESYNC_TIER_SLOT_KEY = "desync_tier:{tier}:{terminal_id}:{master_id}"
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
        _TIER_SLOT_TTL_MEDIUM = 180
        _MEDIUM_TIER_IDX = 1

        position_side = "long" if side == "B" else "short"

        followers_key_str = f"followers:master:{master_id}"
        raw_followers = await self.redis.hgetall(followers_key_str)
        if not raw_followers:
            return

        terminal_ids = []
        for tid_bytes in raw_followers:
            try:
                terminal_ids.append(int(
                    tid_bytes.decode() if isinstance(tid_bytes, bytes) else tid_bytes
                ))
            except (ValueError, TypeError):
                continue

        if not terminal_ids:
            return

        # Читаем MEDIUM slots + order_map entries одним pipeline
        order_map_key = f"master:{master_id}:order_map:{master_oid}"
        meta_key_fmt = f"master:{master_id}:order_meta:{master_oid}"

        pipe = self.redis.pipeline()
        for tid in terminal_ids:
            pipe.get(_DESYNC_TIER_SLOT_KEY.format(
                tier="medium", terminal_id=tid, master_id=master_id
            ))
            # Читаем follower_oid из order_map чтобы почистить rev_order_map
            pipe.hget(order_map_key, str(tid))
        results = await pipe.execute()

        slot_raws = results[0::2]
        foid_raws = results[1::2]

        for tid, slot_raw, foid_raw in zip(terminal_ids, slot_raws, foid_raws):
            # ── Чистим order_map / order_meta / rev_order_map ──────────────
            # Это нужно чтобы reconciliation MEDIUM не перегенерировал
            # missing_order entry сразу после того как мы его убрали из slot.
            # result_consumer тоже чистит order_map, но только после обработки
            # cancel-результата, что может прийти позже.
            if foid_raw is not None:
                try:
                    foid = int(foid_raw.decode() if isinstance(foid_raw, bytes) else foid_raw)
                    rev_key = f"master:{master_id}:rev_order_map:{tid}"
                    cleanup_pipe = self.redis.pipeline()
                    cleanup_pipe.hdel(order_map_key, str(tid))
                    cleanup_pipe.hdel(meta_key_fmt, str(tid))
                    cleanup_pipe.hdel(rev_key, str(foid))
                    await cleanup_pipe.execute()
                    log.info(
                        "fw_order_map_cleared_on_master_cancel",
                        master_id=master_id,
                        master_oid=master_oid,
                        terminal_id=tid,
                        follower_oid=foid,
                    )
                except (ValueError, TypeError):
                    pass

            # ── Чистим MEDIUM slot ──────────────────────────────────────────
            if not slot_raw:
                continue
            try:
                existing: list[dict] = orjson.loads(slot_raw)
            except Exception:
                continue

            updated = [
                d for d in existing
                if not (
                    # Убираем и fill_watcher-owned, и reconciliation-owned entries
                    # для этого master_oid — мастер намеренно отменил ордер.
                        d.get("master_oid") == master_oid
                        and d.get("coin") == coin
                )
            ]

            if len(updated) == len(existing):
                continue

            payload = orjson.dumps(updated)
            try:
                await self.redis.eval(
                    _LUA_TIER_MERGE,
                    3,
                    _DESYNC_TIER_SLOT_KEY.format(tier="fast", terminal_id=tid, master_id=master_id),
                    _DESYNC_TIER_SLOT_KEY.format(tier="medium", terminal_id=tid, master_id=master_id),
                    _DESYNC_TIER_SLOT_KEY.format(tier="slow", terminal_id=tid, master_id=master_id),
                    payload,
                    str(_TIER_SLOT_TTL_MEDIUM),
                    str(_MEDIUM_TIER_IDX),
                )
                log.info(
                    "fw_medium_slot_cleared_on_master_cancel",
                    master_id=master_id,
                    master_oid=master_oid,
                    terminal_id=tid,
                    coin=coin,
                    position_side=position_side,
                    remaining=len(updated),
                )
            except Exception as exc:
                log.warning(
                    "fw_medium_slot_clear_error",
                    master_id=master_id,
                    master_oid=master_oid,
                    terminal_id=tid,
                    error=str(exc),
                )
        # ── резолвим DB-записи для этого master_oid ───────────────────
        await self._resolve_fw_desync_db(master_id, master_oid, coin)

    async def _resolve_fw_desync_db(
            self,
            master_id: int,
            master_oid: int,
            coin: str,
    ) -> None:
        """Mark fill_watcher missing_order DB rows as resolved for this master_oid.

        Called when master cancels an order — the corresponding fill_watcher
        desync row is no longer relevant regardless of position_side, since
        the master itself closed the order intentionally.
        """
        if self.session_factory is None:
            return

        try:
            async with self.session_factory() as session:
                try:
                    rows = (await session.execute(
                        update(TerminalDesync)
                        .where(
                            TerminalDesync.master_id == master_id,
                            TerminalDesync.coin == coin,
                            TerminalDesync.desync_type == "missing_order",
                            TerminalDesync.resolved_at.is_(None),
                            TerminalDesync.detail["master_oid"].astext == str(master_oid),
                        )
                        .values(
                            resolved_at=datetime.now(timezone.utc),
                            auto_resolved=True,
                        )
                        .returning(TerminalDesync.id)
                    )).scalars().all()
                    await session.commit()
                    if rows:
                        log.info(
                            "fw_desync_db_resolved_on_master_cancel",
                            master_id=master_id,
                            master_oid=master_oid,
                            coin=coin,
                            rows=len(rows),
                        )
                except Exception as exc:
                    await session.rollback()
                    log.warning(
                        "fw_desync_db_resolve_error",
                        master_id=master_id,
                        master_oid=master_oid,
                        error=str(exc),
                    )
        except Exception as exc:
            log.warning(
                "fw_desync_db_session_error",
                master_id=master_id,
                master_oid=master_oid,
                error=str(exc),
            )
