"""Periodic reconciliation service: detects follower desync from master state.

Detects five classes of desync using a TIERED reconciliation model:

  FAST loop (every ~20s, Redis-only, zero exchange calls):
    missing_position    — master has open side, follower doesn't
    unexpected_position — follower has side master never opened
    size_mismatch       — both open but follower size drifts > 20%

  MEDIUM loop (every ~45s, selective exchange API — limit orders only):
    missing_order       — coordinator placed a limit for this follower
                          but the order is no longer on the exchange

  SLOW loop (every ~600s, full frontendOpenOrders — stops audit):
    missing_stops       — coordinator placed TP/SL but stops are gone
                          from exchange (grouped per coin+position_side)

Rationale: exchange API calls are the most expensive action in the system.
Position checks (Redis-only) run very frequently for tight latency.
Limit-order verification runs at medium cadence (orders fill quickly or
timeout via FillWatcher). TP/SL stops are long-lived → slow audit is fine.

Active desyncs are stored in two places:
  Redis: desync:{terminal_id}:{master_id}  — JSON list (TTL 1 h),
         read by the dashboard for real-time display.
  PostgreSQL: terminal_desyncs — full history with resolved_at tracking.

When all three tiers together find no desyncs for a (terminal, master) pair,
any previously open DB rows are auto-resolved — but only when every tier
has reported at least once, to avoid spurious resolves on cold start or
when a tier is temporarily down.

──────────────────────────────────────────────────────────────────────────────
PATCHES APPLIED IN THIS REVISION
──────────────────────────────────────────────────────────────────────────────
  1. Atomic Lua tier merge (_LUA_TIER_MERGE): read all 3 tier slots and
     write this tier's slot in a single Redis round-trip, eliminating the
     per-pair asyncio.Lock and the two-pipeline GET×3 + SET pattern.
  2. Tier slots use an explicit empty-marker (`[]`) instead of DELETE, so
     missing slots (None) reliably mean "tier never reported / fell over".
     Tier liveness is tracked via per-tier heartbeat keys (`recon_tier_hb:*`)
     written at the end of each successful tier cycle. A missing slot
     combined with a dead heartbeat means the tier is degraded — we
     auto-resolve on the surviving tiers and emit a warning, instead of
     stalling forever in indeterminate state. Slot TTLs were widened to
     `4×interval` for all three tiers (was `2×` for slow).
  3. `_get_active_master_ids` caches results for 30s to avoid repeated
     SCAN of `followers:master:*` from three concurrent tier loops.
  4. `terminal_desync_state_change` log lines fire only on state change.
     The state signature now includes a per-entry "in-DB" bit, so a
     desync graduating from streak-pending to DB-recorded triggers a
     fresh log line — operators don't see silent DB inserts. Persistent
     unchanged states degrade to log.debug.
  5. Follower position parsing extracted into `_parse_follower_sides` and
     memoised on the follower dict to avoid duplicate Decimal coercion
     across FAST and MEDIUM tiers.
  6. Lock map and state-signature map cleaned up on auto-resolve to
     prevent unbounded growth across long uptimes.
  7. Transient exchange API errors in MEDIUM/SLOW now refresh the
     existing tier slot's TTL (`_refresh_tier_slot_ttl`) so a temporary
     outage cannot age a slot out and tip the pair into indeterminate
     state. Long outages are still caught by the heartbeat mechanism.
  8. Global API semaphore (`_global_api_sem`, default 50) caps total
     concurrent exchange calls across all masters and tiers — without it
     N masters × _CONCURRENT_ORDER_CHECKS per master can fan out to
     hundreds of simultaneous calls under load.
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
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.common.exchange.pool import ExchangeClientPool
from src.common.models import Master, TerminalDesync

log = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Redis key layout (mirrors master_listener / task_generator / fill_watcher)
# ---------------------------------------------------------------------------

_FOLLOWERS_PREFIX = "followers:master:"
_POSITIONS_KEY = "master:{master_id}:positions"
_ORDER_META_KEY = "master:{master_id}:order_meta:{master_oid}"

_DESYNC_REDIS_KEY = "desync:{terminal_id}:{master_id}"
_DESYNC_TS_KEY = "desync:{terminal_id}:{master_id}:ts"
_DESYNC_REDIS_TTL = 3600  # 1 h

# Per-(terminal, master) hash: field="{coin}:{side}" → HINCRBY streak count.
# Evaluated only for position-level desyncs in the FAST loop.
_DESYNC_STREAK_HASH_KEY = "desync_streak:{terminal_id}:{master_id}"

# Per-tier slot. Holds latest findings for a single tier.
# Value is JSON list — `[]` is meaningful ("tier ran, found nothing");
# absence (key missing / TTL'd out) means "tier hasn't reported recently".
_DESYNC_TIER_SLOT_KEY = "desync_tier:{tier}:{terminal_id}:{master_id}"

# Atomic tier-slot merge: read all 3 slots + write this tier's slot in one RTT.
# Returns the slot values BEFORE the write so Python can classify tiers.
# Skips the SET when the payload is unchanged (only refreshes TTL) — saves
# Redis write QPS for quiescent pairs whose state rarely changes.
# KEYS: 1=fast_slot, 2=medium_slot, 3=slow_slot
# ARGV: 1=my_payload, 2=ttl_s, 3=tier_idx (0=fast,1=medium,2=slow)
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

# Lua compare-and-set: write desync payload only if current timestamp is older.
_LUA_DESYNC_SET = """
local cur_ts = tonumber(redis.call('GET', KEYS[2])) or 0
if cur_ts >= tonumber(ARGV[2]) then
    return 0
end
redis.call('SET', KEYS[1], ARGV[1])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
redis.call('SET', KEYS[2], ARGV[2])
redis.call('EXPIRE', KEYS[2], tonumber(ARGV[3]))
return 1
"""

# ---------------------------------------------------------------------------
# Tuning
# ---------------------------------------------------------------------------

# Per-master parallel exchange-API calls. Sized for the worst case of one
# fat master with ~5 k followers — 16 in-flight calls × 50 ms ≈ 16 s for
# 5 k terminals, well inside MEDIUM_INTERVAL_S=45 s with rate-limit headroom.
_CONCURRENT_ORDER_CHECKS = 16
# Worker pool size for queue-based fan-out.  At 5 masters × ~1 k followers
# each, 128 is plenty; larger values just add scheduler / memory overhead.
_MAX_CONCURRENT_FOLLOWERS = 128

# FAST tier sharding: process 1/_FAST_SHARD_N of followers per cycle.
# Full positional pass = _FAST_SHARD_N × FAST_INTERVAL_S = 5×20 = 100 s,
# which is well within the FAST slot TTL.  MEDIUM and SLOW are IO-bound
# (most followers skip without an API call) so they don't need sharding.
_FAST_SHARD_N = 5
_MIN_POSITION_SIZE = Decimal("0.0001")
_ORDER_GRACE_PERIOD_S = 90       # skip orders placed within last N seconds
_ORDER_MAP_MAX_AGE_S = 86_400    # skip entries older than 24 h (stale)
_SIZE_DRIFT_THRESHOLD = Decimal("0.20")
_POSITION_DESYNC_MIN_STREAK = 2  # consecutive FAST cycles before writing to DB

# Tier intervals — exported so callers/tests can override
FAST_INTERVAL_S = 20          # base for heartbeat/slot TTL calculations
FAST_FULL_SWEEP_INTERVAL_S = 600  # safety-net full-sweep cadence
_EVENT_DEBOUNCE_S = 5             # dirty-pair drain cadence
MEDIUM_INTERVAL_S = 60
SLOW_INTERVAL_S = 240

_MASTER_CONCURRENCY = 10

# Cap the per-master pipeline size so a single fat master (e.g. 5 k followers)
# cannot freeze the event loop on serialisation.  500 followers × 4 commands
# = 2 000 commands per pipeline, ~10–20 ms of CPU on the Python side.
_FAST_TERMINAL_BATCH = 500

# Same idea for MEDIUM/SLOW order_map fetches: we issue an HGETALL per
# follower then fan-out HGETs.  Splitting into 1 000-follower chunks keeps
# pipeline allocations and Redis reply parsing bounded.
_ORDER_MAP_TERMINAL_BATCH = 1000

# Cache TTL for the active master-id list (Patch 3)
_MASTER_IDS_CACHE_TTL_S = 30.0

# Separate ceilings for MEDIUM and SLOW API calls.
# Keeping them independent prevents a burst of MEDIUM limit-order checks from
# starving SLOW stop-audit calls and vice-versa.
_MEDIUM_API_CONCURRENCY = 25
_SLOW_API_CONCURRENCY = 15

# Per-tier heartbeat key. Updated at end of each successful tier cycle.
# Used to detect a wedged or dead tier so its absence stops blocking auto-resolve.
_TIER_HEARTBEAT_KEY = "recon_tier_hb:{tier}:{shard}"
_TIER_HEARTBEAT_TTL_S: dict[str, int] = {
    "fast": FAST_INTERVAL_S * 5,
    "medium": MEDIUM_INTERVAL_S * 5,
    "slow": SLOW_INTERVAL_S * 5,
}
_TIER_HEALTH_CACHE_TTL_S = 5.0  # in-process cache for the 3-key heartbeat read

# Permanent marker written once when a tier runs for the first time.
# Unlike the heartbeat (which TTLs out), this key has no expiry.
# Its presence distinguishes "tier crashed / heartbeat expired" from
# "tier has literally never run since coordinator start".
_TIER_INIT_KEY = "recon_tier_initialized:{tier}:{shard}"

# Per-tier slot TTL.
# FAST uses sharding (N=_FAST_SHARD_N), so a follower's slot is written once
# per full pass (N × interval).  We keep 4 full passes before expiry.
# MEDIUM and SLOW are not sharded: 4× interval is sufficient.
_TIER_SLOT_TTL_S: dict[str, int] = {
    # Event-driven: active pairs get slot refreshed on every event.
    # Quiescent pairs rely on the safety-net sweep; must outlive a full
    # shard pass (FAST_FULL_SWEEP_INTERVAL_S × _FAST_SHARD_N) with headroom.
    "fast": FAST_FULL_SWEEP_INTERVAL_S * _FAST_SHARD_N * 3,  # 4500 s
    "medium": MEDIUM_INTERVAL_S * 4,                          # 180 s
    "slow": SLOW_INTERVAL_S * 4,                              # 480 s
}

# How long a pair may stay indeterminate before we force-promote the missing
# tiers to degraded and proceed with the surviving tiers' data.
# Anchored to the slowest tier so we don't prematurely promote SLOW before
# it has had a chance to complete its first cycle.
# _INDETERMINATE_PROMOTE_S = float(max(FAST_INTERVAL_S, MEDIUM_INTERVAL_S, SLOW_INTERVAL_S) * 2)
_INDETERMINATE_PROMOTE_S = 120

# Max concurrent PostgreSQL sessions. Bulk insert/update ops need far fewer
# connections than the old per-pair SELECT+INSERT approach.
_DB_CONCURRENCY = 10


# ---------------------------------------------------------------------------
# Helpers — order_map fetch
# ---------------------------------------------------------------------------

_REV_ORDER_MAP_KEY = "master:{master_id}:rev_order_map:{terminal_id}"


async def _fetch_order_map_by_terminal(
    redis: Any,
    master_id: int,
    followers: list[dict],
    stops_only: bool = False,
    limits_only: bool = False,
) -> dict[int, dict[int, dict]]:
    """Return {terminal_id: {master_oid: meta_dict}} using the reverse index.

    Replaces the SCAN of master:{mid}:order_map:* keys.  At 5 k terminals
    a SCAN had to touch potentially thousands of Redis keyspace entries per
    MEDIUM/SLOW cycle; the reverse index turns that into two pipelined
    round-trips: one HGETALL per terminal to get (follower_oid→master_oid),
    then one HGET per (terminal, master_oid) pair to fetch order_meta.

    stops_only=True  → only entries where tpsl is set  (SLOW loop)
    limits_only=True → only entries where tpsl is None (MEDIUM loop)
    """
    if not followers:
        return {}

    # Round-trip 1: fetch the entire rev_order_map hash for every follower.
    # Chunk by _ORDER_MAP_TERMINAL_BATCH to bound pipeline size — at 5 k
    # followers a single pipeline would queue 5 k commands and stall the
    # event loop on serialisation.
    rev_maps: list[dict] = []
    for i in range(0, len(followers), _ORDER_MAP_TERMINAL_BATCH):
        chunk = followers[i : i + _ORDER_MAP_TERMINAL_BATCH]
        pipe = redis.pipeline()
        for f in chunk:
            pipe.hgetall(
                _REV_ORDER_MAP_KEY.format(
                    master_id=master_id, terminal_id=f["terminal_id"]
                )
            )
        rev_maps.extend(await pipe.execute())

    # Build a flat list of (terminal_id, follower_oid, master_oid) triples.
    lookup: list[tuple[int, int, int]] = []
    for f, rev_raw in zip(followers, rev_maps):
        tid = f["terminal_id"]
        for foid_b, moid_b in rev_raw.items():
            try:
                foid = int(foid_b.decode() if isinstance(foid_b, bytes) else foid_b)
                moid = int(moid_b.decode() if isinstance(moid_b, bytes) else moid_b)
                lookup.append((tid, foid, moid))
            except Exception:
                continue

    if not lookup:
        return {}

    # Round-trip 2: fetch per-(terminal, master_oid) meta — same chunking
    # rationale; lookup may be ~5–10× lookup cardinality so we batch by
    # _ORDER_MAP_TERMINAL_BATCH * 4 ≈ 4 000 commands per pipeline.
    meta_chunk = _ORDER_MAP_TERMINAL_BATCH * 4
    meta_raws: list = []
    for i in range(0, len(lookup), meta_chunk):
        chunk = lookup[i : i + meta_chunk]
        pipe = redis.pipeline()
        for tid, _foid, moid in chunk:
            pipe.hget(
                _ORDER_META_KEY.format(master_id=master_id, master_oid=moid),
                str(tid),
            )
        meta_raws.extend(await pipe.execute())

    result: dict[int, dict[int, dict]] = {}
    for (tid, foid, moid), meta_raw in zip(lookup, meta_raws):
        meta: dict = {}
        if meta_raw:
            try:
                meta = orjson.loads(meta_raw)
            except Exception:
                pass
        tpsl = meta.get("tpsl")

        if stops_only and not tpsl:
            continue
        if limits_only and tpsl:
            continue

        result.setdefault(tid, {})[moid] = {
            "follower_oid": foid,
            "coin": meta.get("coin"),
            "side": meta.get("side"),
            "position_side": meta.get("position_side"),
            "tpsl": tpsl,
            "is_reduce_only": meta.get("is_reduce_only", False),
            "price": meta.get("price"),
            "stored_at": meta.get("stored_at"),
        }

    return result


# ---------------------------------------------------------------------------
# Helpers — follower position normalization (Patch 5)
# ---------------------------------------------------------------------------

def _parse_follower_sides(follower: dict) -> dict[str, dict[str, Decimal]]:
    """Normalize raw `position_sizes` into {coin: {long: Decimal, short: Decimal}}.

    Memoised on the follower dict (`_parsed_sides`) so FAST and MEDIUM tiers
    don't redo the same Decimal coercion. Followers are ephemeral per-cycle
    objects from `_get_followers`, so the cache scope is naturally bounded.
    """
    cached = follower.get("_parsed_sides")
    if cached is not None:
        return cached

    sides: dict[str, dict[str, Decimal]] = {}
    raw_positions: dict[str, str] = follower.get("position_sizes") or {}
    for coin, szi_raw in raw_positions.items():
        try:
            sz = Decimal(str(szi_raw or "0"))
            abs_sz = sz.copy_abs()
            if abs_sz < _MIN_POSITION_SIZE:
                continue
            entry = sides.setdefault(
                coin, {"long": Decimal(0), "short": Decimal(0)}
            )
            if sz > 0:
                entry["long"] = abs_sz
            else:
                entry["short"] = abs_sz
        except Exception:
            pass

    follower["_parsed_sides"] = sides
    return sides


def _state_signature(
    combined: list[dict],
    db_eligible_keys: set[tuple[str, str | None, str | None]] | None = None,
) -> str:
    """Stable signature of the combined desync set, used for state-change detection.

    `db_eligible_keys` are the (type, coin, side) triples that are about to
    be written to the DB on this cycle (i.e. they passed any streak debounce).
    Including a 'D'/'P' bit per entry means a desync that *graduates* from
    pending-streak to DB-recorded triggers a fresh state_change log line, so
    the operator never sees a silent DB insert.
    """
    if not combined:
        return ""
    db_keys = db_eligible_keys or set()
    parts = sorted(
        f"{d.get('type','')}:{d.get('coin','')}:{d.get('side','')}:"
        f"{'D' if (d.get('type'), d.get('coin'), d.get('side')) in db_keys else 'P'}"
        for d in combined
    )
    return "|".join(parts)


# ---------------------------------------------------------------------------
# Main service
# ---------------------------------------------------------------------------


class ReconciliationService:
    """Periodically compare follower terminal state against master expectations.

    Three independent async loops run concurrently:
      - _fast_loop:   position desync via Redis only
      - _medium_loop: limit order desync via selective exchange API
      - _slow_loop:   TP/SL stop desync via full frontendOpenOrders audit
    """

    def __init__(
        self,
        redis: Any,
        session_factory: async_sessionmaker,
        exchange_pool: ExchangeClientPool,
        interval_s: int = FAST_INTERVAL_S,
        shard_index: int = 0,
        total_shards: int = 1,
    ) -> None:
        self.redis = redis
        self.session_factory = session_factory
        self.exchange_pool = exchange_pool
        self.interval_s = interval_s  # unused by tiered loops; kept for compat
        self.shard_index = shard_index
        self.total_shards = total_shards
        self.running = False

        # Patch 4 — last seen state signature per (master, terminal) for
        # state-change-only logging.
        self._last_state_signature: dict[tuple[int, int], str] = {}

        # Patch 3 — cached active master ids.
        self._master_ids_cache: list[int] = []
        self._master_ids_cached_at: float = 0.0

        # Patch (review #2) — in-process cache for tier health (heartbeat
        # presence). Reduces 3 GETs per emit to ~3 GETs per 5 s.
        self._tier_health_cache: tuple[dict[str, bool], float] | None = None

        # Separate ceilings for MEDIUM and SLOW exchange API calls so a
        # burst of limit-order checks cannot starve stop-audit calls.
        self._medium_api_sem = asyncio.Semaphore(_MEDIUM_API_CONCURRENCY)
        self._slow_api_sem = asyncio.Semaphore(_SLOW_API_CONCURRENCY)
        self._db_sem = asyncio.Semaphore(_DB_CONCURRENCY)

        # Tracks when a pair first entered indeterminate state (monotonic clock).
        # If a pair stays indeterminate longer than _INDETERMINATE_PROMOTE_S,
        # the missing tiers are force-promoted to degraded.
        self._indeterminate_since: dict[tuple[int, int], float] = {}

        # FAST tier shard counter — incremented every cycle so each cycle
        # visits a different 1/_FAST_SHARD_N slice of followers.
        self._fast_tick: int = 0

        # Event-driven dirty sets: populated by _event_listener, drained by
        # _event_driven_loop.  Swapped atomically (no await between read+clear).
        self._dirty_pairs: set[tuple[int, int]] = set()
        self._dirty_masters: set[int] = set()

    def _owns(self, master_id: int) -> bool:
        return (master_id % self.total_shards) == self.shard_index

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self.running = True
        log.info(
            "reconciliation_starting",
            fast_sweep_s=FAST_FULL_SWEEP_INTERVAL_S,
            event_debounce_s=_EVENT_DEBOUNCE_S,
            medium_s=MEDIUM_INTERVAL_S,
            slow_s=SLOW_INTERVAL_S,
            shard_index=self.shard_index,
            total_shards=self.total_shards,
        )
        await asyncio.gather(
            self._event_listener(),
            self._event_driven_loop(),
            self._fast_loop(initial_delay=FAST_FULL_SWEEP_INTERVAL_S),
            self._medium_loop(initial_delay=MEDIUM_INTERVAL_S),
            self._slow_loop(initial_delay=SLOW_INTERVAL_S),
        )

    async def stop(self) -> None:
        self.running = False

    # ------------------------------------------------------------------
    # Internal — tier health (Patch review #2 + #3)
    # ------------------------------------------------------------------

    async def _record_tier_heartbeat(self, tier: str) -> None:
        """Stamp the tier's heartbeat key. Called at end of each successful cycle.

        Heartbeat absence (key TTL'd out) is the signal that a tier is dead /
        wedged, which lets `_emit_tier_result` proceed with auto-resolve based
        on the surviving tiers instead of stalling forever in indeterminate.
        """
        try:
            pipe = self.redis.pipeline()
            # Heartbeat — expires so a crashed tier is eventually detectable.
            pipe.set(
                _TIER_HEARTBEAT_KEY.format(tier=tier, shard=self.shard_index),
                str(int(time.time())),
                ex=_TIER_HEARTBEAT_TTL_S[tier],
            )
            # Init marker — no TTL; SET NX means it's written only on the
            # first successful run and is never overwritten or expired.
            pipe.set(
                _TIER_INIT_KEY.format(tier=tier, shard=self.shard_index),
                "1",
                nx=True,
            )
            await pipe.execute()
        except Exception as exc:
            log.warning("tier_heartbeat_write_failed", tier=tier, error=str(exc))

    async def _get_tier_health(self) -> dict[str, bool]:
        """Return {tier: alive_bool} based on heartbeat presence.

        Cached in-process for `_TIER_HEALTH_CACHE_TTL_S` seconds because
        `_emit_tier_result` runs once per follower per tier — without
        caching this would be 3 GETs × N_followers × 3 tiers per cycle.
        """
        now = time.monotonic()
        if self._tier_health_cache and self._tier_health_cache[1] > now:
            return self._tier_health_cache[0]
        try:
            pipe = self.redis.pipeline()
            for t in ("fast", "medium", "slow"):
                pipe.get(_TIER_HEARTBEAT_KEY.format(tier=t, shard=self.shard_index))
                pipe.get(_TIER_INIT_KEY.format(tier=t, shard=self.shard_index))
            raws = await pipe.execute()
        except Exception as exc:
            log.warning("tier_health_read_failed", error=str(exc))
            # Fail safe: assume all tiers alive and initialized.
            health = {
                f"{t}_{k}": True
                for t in ("fast", "medium", "slow")
                for k in ("alive", "initialized")
            }
            self._tier_health_cache = (health, now + _TIER_HEALTH_CACHE_TTL_S)
            return health
        health = {}
        for i, t in enumerate(("fast", "medium", "slow")):
            health[f"{t}_alive"] = raws[i * 2] is not None
            health[f"{t}_initialized"] = raws[i * 2 + 1] is not None
        self._tier_health_cache = (health, now + _TIER_HEALTH_CACHE_TTL_S)
        return health

    async def _refresh_tier_slot_ttl(
        self, tier: str, master_id: int, terminal_id: int
    ) -> None:
        """Extend the TTL on an existing tier slot without changing its payload.

        Used when an exchange API call fails: we don't want a transient API
        outage to silently expire the slot and tip the pair into
        indeterminate state. EXPIRE on a missing key is a no-op (returns 0),
        which is fine — heartbeat-based degradation handles long outages.
        """
        try:
            await self.redis.expire(
                _DESYNC_TIER_SLOT_KEY.format(
                    tier=tier, terminal_id=terminal_id, master_id=master_id
                ),
                _TIER_SLOT_TTL_S.get(tier, 600),
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Loop drivers
    # ------------------------------------------------------------------

    async def _fast_loop(self, initial_delay: float = 0) -> None:
        """Safety-net full sweep. Runs infrequently; event-driven loop handles hot path."""
        await asyncio.sleep(initial_delay)
        while self.running:
            try:
                await self._run_fast()
            except Exception as exc:
                log.error("fast_loop_error", error=str(exc))
            await asyncio.sleep(FAST_FULL_SWEEP_INTERVAL_S)

    async def _medium_loop(self, initial_delay: float = 0) -> None:
        await asyncio.sleep(initial_delay)
        while self.running:
            try:
                await self._run_medium()
            except Exception as exc:
                log.error("medium_loop_error", error=str(exc))
            await asyncio.sleep(MEDIUM_INTERVAL_S)

    async def _slow_loop(self, initial_delay: float = 0) -> None:
        await asyncio.sleep(initial_delay)
        while self.running:
            try:
                await self._run_slow()
            except Exception as exc:
                log.error("slow_loop_error", error=str(exc))
            await asyncio.sleep(SLOW_INTERVAL_S)

    # ------------------------------------------------------------------
    # Event-driven fast path
    # ------------------------------------------------------------------

    async def _event_listener(self) -> None:
        """Subscribe to follower_change:* and master_change:* pubsub channels.

        Populates _dirty_pairs / _dirty_masters. The listener itself does
        no Redis reads — all fan-out to followers happens in _event_driven_loop
        so the listen coroutine stays non-blocking.
        """
        pubsub = self.redis.pubsub()
        try:
            await pubsub.psubscribe("follower_change:*", "master_change:*")
            async for msg in pubsub.listen():
                if not self.running:
                    break
                if msg.get("type") != "pmessage":
                    continue
                channel = msg.get("channel", b"")
                if isinstance(channel, bytes):
                    channel = channel.decode()
                raw_data = msg.get("data", b"")
                if isinstance(raw_data, bytes):
                    raw_data = raw_data.decode()
                try:
                    if channel.startswith("follower_change:"):
                        terminal_id = int(channel.rsplit(":", 1)[-1])
                        payload: dict = orjson.loads(raw_data) if raw_data else {}
                        master_id = payload.get("master_id")
                        if master_id and self._owns(int(master_id)):
                            self._dirty_pairs.add((int(master_id), terminal_id))
                    elif channel.startswith("master_change:"):
                        master_id = int(channel.rsplit(":", 1)[-1])
                        if self._owns(master_id):
                            self._dirty_masters.add(master_id)
                except Exception as exc:
                    log.debug("event_listener_parse_error", channel=channel, error=str(exc))
        except asyncio.CancelledError:
            pass
        finally:
            try:
                await pubsub.punsubscribe()
            except Exception:
                pass

    async def _event_driven_loop(self) -> None:
        """Drain dirty pairs every _EVENT_DEBOUNCE_S seconds.

        Writes the FAST heartbeat so MEDIUM/SLOW tier health checks see this
        shard as alive regardless of how infrequently the safety-net sweep runs.
        """
        while self.running:
            await asyncio.sleep(_EVENT_DEBOUNCE_S)
            await self._record_tier_heartbeat("fast")

            if not self._dirty_pairs and not self._dirty_masters:
                continue

            # Swap atomically — no await between read and clear.
            pairs = self._dirty_pairs
            masters = self._dirty_masters
            self._dirty_pairs = set()
            self._dirty_masters = set()

            # Expand master-level signals to (master_id, terminal_id) pairs.
            for master_id in masters:
                followers = await self._get_followers(master_id)
                for f in followers:
                    pairs.add((master_id, f["terminal_id"]))

            if not pairs:
                continue

            by_master: dict[int, list[int]] = {}
            for master_id, terminal_id in pairs:
                by_master.setdefault(master_id, []).append(terminal_id)

            # Split each master's terminal list into _FAST_TERMINAL_BATCH-sized
            # chunks so a single fat master (thousands of followers) doesn't
            # generate a giant pipeline that freezes the event loop.
            jobs: list[tuple[int, list[int]]] = []
            for mid, tids in by_master.items():
                for i in range(0, len(tids), _FAST_TERMINAL_BATCH):
                    jobs.append((mid, tids[i : i + _FAST_TERMINAL_BATCH]))

            sem = asyncio.Semaphore(_MASTER_CONCURRENCY)

            async def _bounded_event(mid: int, tids: list[int]) -> None:
                async with sem:
                    await self._reconcile_master_fast(
                        mid,
                        terminal_ids_filter=frozenset(tids),
                        event_driven=True,
                    )

            results = await asyncio.gather(
                *[_bounded_event(mid, tids) for mid, tids in jobs],
                return_exceptions=True,
            )
            for (mid, _tids), exc in zip(jobs, results):
                if isinstance(exc, Exception):
                    log.error("event_driven_master_error", master_id=mid, error=str(exc))

            log.debug(
                "event_driven_processed",
                pairs=len(pairs),
                masters_affected=len(by_master),
                batches=len(jobs),
            )

    # ------------------------------------------------------------------
    # Tier runners — fan out to per-master tasks
    # ------------------------------------------------------------------

    async def _run_fast(self) -> None:
        master_ids = await self._get_active_master_ids()
        if not master_ids:
            await self._record_tier_heartbeat("fast")
            return
        shard_idx = self._fast_tick % _FAST_SHARD_N
        sem = asyncio.Semaphore(_MASTER_CONCURRENCY)

        async def _bounded(mid: int) -> None:
            async with sem:
                await self._reconcile_master_fast(mid, shard_idx=shard_idx)

        results = await asyncio.gather(
            *[_bounded(mid) for mid in master_ids], return_exceptions=True
        )
        for mid, exc in zip(master_ids, results):
            if isinstance(exc, Exception):
                log.error("fast_master_error", master_id=mid, error=str(exc))
        self._fast_tick += 1
        await self._record_tier_heartbeat("fast")

    async def _run_medium(self) -> None:
        master_ids = await self._get_active_master_ids()
        if not master_ids:
            await self._record_tier_heartbeat("medium")
            return
        sem = asyncio.Semaphore(_MASTER_CONCURRENCY)

        async def _bounded(mid: int) -> None:
            async with sem:
                await self._reconcile_master_medium(mid)

        results = await asyncio.gather(
            *[_bounded(mid) for mid in master_ids], return_exceptions=True
        )
        for mid, exc in zip(master_ids, results):
            if isinstance(exc, Exception):
                log.error("medium_master_error", master_id=mid, error=str(exc))
        await self._record_tier_heartbeat("medium")

    async def _run_slow(self) -> None:
        master_ids = await self._get_active_master_ids()
        if not master_ids:
            await self._record_tier_heartbeat("slow")
            return
        sem = asyncio.Semaphore(_MASTER_CONCURRENCY)

        async def _bounded(mid: int) -> None:
            async with sem:
                await self._reconcile_master_slow(mid)

        results = await asyncio.gather(
            *[_bounded(mid) for mid in master_ids], return_exceptions=True
        )
        for mid, exc in zip(master_ids, results):
            if isinstance(exc, Exception):
                log.error("slow_master_error", master_id=mid, error=str(exc))
        await self._record_tier_heartbeat("slow")

    # ------------------------------------------------------------------
    # Per-master dispatchers
    # ------------------------------------------------------------------

    async def _reconcile_master_fast(
        self,
        master_id: int,
        shard_idx: int = 0,
        terminal_ids_filter: frozenset[int] | None = None,
        event_driven: bool = False,
    ) -> None:
        """Batch-pipelined FAST tier: two round-trips replace N×fan-out coroutines.

        Round-trip 1 (read): streak hash + 3 tier slots for every follower in
        the current shard — one pipeline, no per-follower awaits.

        Compute phase (pure Python, no awaits): position diff, streak debounce,
        tier classification, combined-state build.  Because there is no await
        between the two round-trips, asyncio cannot schedule any other coroutine
        — the merge is inherently serialised without explicit locks.

        Round-trip 2 (write): streak increments + FAST tier slot + combined
        desync key — again a single pipeline.

        DB inserts and resolve operations are deferred via asyncio.create_task
        so they never block the FAST cycle; _db_sem caps PostgreSQL concurrency.
        """
        followers = await self._get_followers(master_id)
        if not followers:
            return
        if terminal_ids_filter is not None:
            followers = [f for f in followers if f["terminal_id"] in terminal_ids_filter]
        elif _FAST_SHARD_N > 1:
            followers = [f for f in followers if f["terminal_id"] % _FAST_SHARD_N == shard_idx]
        if not followers:
            return

        master_positions = await self._get_master_positions(master_id)
        health = await self._get_tier_health()  # in-process cache

        # ── Round-trip 1: streak hash + 3 tier slots per follower ────────────
        pipe = self.redis.pipeline()
        for f in followers:
            tid = f["terminal_id"]
            pipe.hgetall(_DESYNC_STREAK_HASH_KEY.format(terminal_id=tid, master_id=master_id))
            pipe.get(_DESYNC_TIER_SLOT_KEY.format(tier="fast",   terminal_id=tid, master_id=master_id))
            pipe.get(_DESYNC_TIER_SLOT_KEY.format(tier="medium", terminal_id=tid, master_id=master_id))
            pipe.get(_DESYNC_TIER_SLOT_KEY.format(tier="slow",   terminal_id=tid, master_id=master_id))
        rd: list = await pipe.execute()

        now_mono = time.monotonic()
        now_ms = str(int(time.time() * 1000))
        _streak_ttl = max(FAST_INTERVAL_S * _POSITION_DESYNC_MIN_STREAK * 3, 600)
        _zero: dict[str, Decimal] = {"long": Decimal(0), "short": Decimal(0)}

        wp = self.redis.pipeline()
        db_emit: list[tuple[int, list[dict]]] = []    # (tid, desyncs) → _emit_desyncs_db
        resolves: list[tuple[int, bool]] = []          # (tid, is_soft)

        # ── Compute + queue writes (no awaits) ────────────────────────────────
        for i, f in enumerate(followers):
            base = i * 4
            streak_raw: dict = rd[base] or {}
            medium_slot = rd[base + 2]
            slow_slot = rd[base + 3]

            tid = f["terminal_id"]
            pair_key = (master_id, tid)

            follower_sides = _parse_follower_sides(f)
            desyncs: list[dict] = []
            for coin in set(master_positions) | set(follower_sides):
                m = master_positions.get(coin, _zero)
                fo = follower_sides.get(coin, _zero)
                for ps in ("long", "short"):
                    msz, fsz = m[ps], fo[ps]
                    if msz >= _MIN_POSITION_SIZE and fsz < _MIN_POSITION_SIZE:
                        desyncs.append({"type": "missing_position", "coin": coin, "side": ps,
                                        "master_size": str(msz), "follower_size": "0"})
                    elif fsz >= _MIN_POSITION_SIZE and msz < _MIN_POSITION_SIZE:
                        desyncs.append({"type": "unexpected_position", "coin": coin, "side": ps,
                                        "follower_size": str(fsz)})
                    elif msz >= _MIN_POSITION_SIZE and fsz >= _MIN_POSITION_SIZE:
                        denom = max(msz, fsz, Decimal("1e-8"))
                        drift = abs(msz - fsz) / denom
                        if drift > _SIZE_DRIFT_THRESHOLD:
                            desyncs.append({"type": "size_mismatch", "coin": coin, "side": ps,
                                            "master_size": str(msz), "follower_size": str(fsz),
                                            "drift_pct": round(float(drift * 100), 2)})

            if not desyncs and slow_slot:
                try:
                    slow_data = orjson.loads(slow_slot)
                    has_slow_stops = any(d.get("type") == "missing_stops" for d in slow_data)
                    if has_slow_stops:
                        asyncio.create_task(
                            self._refresh_follower_position_cache(master_id, f),
                            name=f"pos_refresh_{master_id}_{tid}",
                        )
                except Exception:
                    pass

            # Streak debounce
            streak_key = _DESYNC_STREAK_HASH_KEY.format(terminal_id=tid, master_id=master_id)
            db_desyncs: list[dict] = []
            if desyncs:
                current_fields = {f"{d['coin']}:{d['side']}" for d in desyncs}
                streak_counts: dict[str, int] = {}
                for k, v in streak_raw.items():
                    ks = k.decode() if isinstance(k, bytes) else k
                    try:
                        streak_counts[ks] = int(v.decode() if isinstance(v, bytes) else v)
                    except (ValueError, TypeError):
                        streak_counts[ks] = 0
                for d in desyncs:
                    field = f"{d['coin']}:{d['side']}"
                    prev_count = streak_counts.get(field, 0)
                    new_count = prev_count + 1
                    wp.hincrby(streak_key, field, 1)

                    if new_count >= _POSITION_DESYNC_MIN_STREAK:
                        db_desyncs.append(d)
                stale = [k for k in streak_counts if k not in current_fields]
                for sf in stale:
                    wp.hdel(streak_key, sf)
                wp.expire(streak_key, _streak_ttl)
            else:
                wp.delete(streak_key)

            # ── FAST slot пишем ВСЕГДА — до проверки indeterminate ───────────────
            # Иначе MEDIUM/SLOW видят FAST slot=None и классифицируют его как
            # indeterminate, создавая бесконечный круговой deadlock.
            payload_for_slot = orjson.dumps(db_desyncs) if db_desyncs else b"[]"
            wp.set(
                _DESYNC_TIER_SLOT_KEY.format(tier="fast", terminal_id=tid, master_id=master_id),
                payload_for_slot,
                ex=_TIER_SLOT_TTL_S["fast"],
            )

            # Tier classification
            tier_raws = [payload_for_slot, medium_slot, slow_slot]
            tier_status: dict[str, str] = {}
            for j, t in enumerate(("fast", "medium", "slow")):
                raw = tier_raws[j]
                if raw is not None:
                    tier_status[t] = "known"
                elif not health.get(f"{t}_alive", True) and health.get(f"{t}_initialized", False):
                    tier_status[t] = "degraded"
                else:
                    tier_status[t] = "indeterminate"

            indeterminate_tiers = [t for t, s in tier_status.items() if s == "indeterminate"]
            if indeterminate_tiers:
                since = self._indeterminate_since.get(pair_key)
                if since is None:
                    self._indeterminate_since[pair_key] = now_mono
                    # slot уже в wp — continue только пропускает combined/DB логику
                    continue
                stalled_s = now_mono - since
                if stalled_s < _INDETERMINATE_PROMOTE_S:
                    continue
                log.error("terminal_desync_indeterminate_stall",
                          master_id=master_id, terminal_id=tid, tier="fast",
                          stalled_s=round(stalled_s, 1), promoted_tiers=indeterminate_tiers)
                del self._indeterminate_since[pair_key]
                for t in indeterminate_tiers:
                    tier_status[t] = "degraded"

            self._indeterminate_since.pop(pair_key, None)

            degraded_tiers = [t for t, s in tier_status.items() if s == "degraded"]

            combined: list[dict] = []
            for j, t in enumerate(("fast", "medium", "slow")):
                if tier_status[t] == "known" and tier_raws[j]:
                    try:
                        combined.extend(orjson.loads(tier_raws[j]))
                    except Exception:
                        pass

            db_eligible_keys = {(d.get("type"), d.get("coin"), d.get("side")) for d in db_desyncs}
            new_sig = _state_signature(combined, db_eligible_keys)
            prev_sig = self._last_state_signature.get(pair_key, "")

            redis_key = _DESYNC_REDIS_KEY.format(terminal_id=tid, master_id=master_id)
            ts_key = _DESYNC_TS_KEY.format(terminal_id=tid, master_id=master_id)

            if combined:
                wp.eval(_LUA_DESYNC_SET, 2, redis_key, ts_key,
                        orjson.dumps(combined), now_ms, str(_DESYNC_REDIS_TTL))
                if new_sig != prev_sig:
                    log.warning("terminal_desync_state_change",
                                master_id=master_id, terminal_id=tid, tier="fast",
                                tier_count=len(desyncs), total_count=len(combined),
                                types=sorted({d["type"] for d in combined}),
                                db_promoted=len(db_eligible_keys),
                                degraded_tiers=degraded_tiers or None,
                                prev_known=bool(prev_sig))
                    self._last_state_signature[pair_key] = new_sig
                else:
                    log.debug("terminal_desync_persists", master_id=master_id,
                              terminal_id=tid, tier="fast", total_count=len(combined))
                if db_desyncs:
                    db_emit.append((tid, db_desyncs))
            else:
                if degraded_tiers:
                    log.error("terminal_desync_resolve_with_degraded_tiers",
                              master_id=master_id, terminal_id=tid, degraded_tiers=degraded_tiers)
                    resolves.append((tid, True))
                else:
                    resolves.append((tid, False))
                self._last_state_signature.pop(pair_key, None)

        # ── Round-trip 2: flush all writes ───────────────────────────────────
        await wp.execute()

        # ── Deferred DB + resolve tasks ──────────────────────────────────────
        for tid, _desyncs in db_emit:
            asyncio.create_task(
                self._emit_desyncs_db(master_id, tid, _desyncs),
                name=f"fast_db_{master_id}_{tid}",
            )
        soft_tids = [tid for tid, soft in resolves if soft]
        hard_tids = [tid for tid, soft in resolves if not soft]
        if soft_tids:
            asyncio.create_task(
                self._batch_soft_resolve(master_id, soft_tids),
                name=f"fast_soft_res_{master_id}",
            )
        if hard_tids:
            asyncio.create_task(
                self._batch_resolve_desyncs(master_id, hard_tids),
                name=f"fast_hard_res_{master_id}",
            )

    async def _refresh_follower_position_cache(
            self, master_id: int, follower: dict
    ) -> None:
        """Принудительно обновить position_sizes в кэше фолловера через API."""
        terminal_id = follower["terminal_id"]
        wallet_address = follower.get("wallet_address")
        if not wallet_address:
            return

        platform = follower.get("platform", "hyperliquid")
        platform_config = follower.get("platform_config") or {}

        try:
            client = self.exchange_pool.get(platform, platform_config)
            state = await asyncio.wait_for(
                client.get_clearinghouse_state(wallet_address), timeout=8
            )
        except Exception as exc:
            log.warning("pos_cache_refresh_failed",
                        terminal_id=terminal_id, error=str(exc))
            return

        # Логика идентична _poll_one: без фильтрации по минимуму,
        # нулевые szi тоже сохраняем (как делает основной поллер)
        position_sizes: dict[str, str] = {}
        for pos_entry in state.get("assetPositions", []) or []:
            position = pos_entry.get("position") or {}
            coin = position.get("coin")
            szi = position.get("szi", "0")
            if coin:
                position_sizes[coin] = str(szi)

        followers_key = f"{_FOLLOWERS_PREFIX}{master_id}"
        raw = await self.redis.hget(followers_key, str(terminal_id))
        if not raw:
            return

        try:
            cached: dict = orjson.loads(raw)
            cached["position_sizes"] = position_sizes
            await self.redis.hset(
                followers_key, str(terminal_id), orjson.dumps(cached)
            )
            log.info("follower_pos_cache_refreshed",
                     terminal_id=terminal_id, coins=list(position_sizes))
        except Exception as exc:
            log.warning("pos_cache_refresh_write_failed",
                        terminal_id=terminal_id, error=str(exc))

    async def _reconcile_master_medium(self, master_id: int) -> None:
        followers = await self._get_followers(master_id)
        if not followers:
            return
        order_map = await _fetch_order_map_by_terminal(
            self.redis, master_id, followers, limits_only=True
        )
        if not order_map:
            # No limit orders tracked.  Emit empty markers to clear stale
            # reconciliation-sourced MEDIUM desyncs.
            # EXCEPTION: preserve any fill_watcher-sourced entries — those
            # are cleared only when fill_watcher explicitly resolves them.
            for f in followers:
                await self._emit_tier_result(
                    master_id, f["terminal_id"],
                    tier="medium", desyncs=[],
                    preserve_fw_sources=True,
                )
            return
        api_sem = asyncio.Semaphore(_CONCURRENT_ORDER_CHECKS)
        await self._fan_out_followers(
            master_id,
            followers,
            self._check_limit_orders,
            order_map=order_map,
            api_sem=api_sem,
        )

    async def _reconcile_master_slow(self, master_id: int) -> None:
        followers = await self._get_followers(master_id)
        if not followers:
            return
        order_map = await _fetch_order_map_by_terminal(
            self.redis, master_id, followers, stops_only=True
        )
        api_sem = asyncio.Semaphore(_CONCURRENT_ORDER_CHECKS)
        await self._fan_out_followers(
            master_id,
            followers,
            self._check_stops,
            order_map=order_map,
            api_sem=api_sem,
        )

    # ------------------------------------------------------------------
    # Generic fan-out worker pool
    # ------------------------------------------------------------------

    async def _fan_out_followers(
        self,
        master_id: int,
        followers: list[dict],
        handler,
        **kwargs: Any,
    ) -> None:
        _STOP = object()
        queue: asyncio.Queue = asyncio.Queue(maxsize=_MAX_CONCURRENT_FOLLOWERS * 2)
        n_workers = min(_MAX_CONCURRENT_FOLLOWERS, len(followers))

        async def _producer() -> None:
            for f in followers:
                await queue.put(f)
            for _ in range(n_workers):
                await queue.put(_STOP)

        async def _worker() -> None:
            while True:
                item = await queue.get()
                if item is _STOP:
                    queue.task_done()
                    break
                try:
                    await handler(master_id, item, **kwargs)
                except Exception as exc:
                    log.error(
                        "follower_handler_error",
                        master_id=master_id,
                        terminal_id=item.get("terminal_id"),
                        handler=handler.__name__,
                        error=str(exc),
                    )
                finally:
                    queue.task_done()

        producer = asyncio.create_task(_producer())
        workers = [asyncio.create_task(_worker()) for _ in range(n_workers)]
        await producer
        await queue.join()
        for w in workers:
            w.cancel()
        await asyncio.gather(*workers, return_exceptions=True)

    # ------------------------------------------------------------------
    # MEDIUM: limit order checks (selective exchange API, no TP/SL)
    # ------------------------------------------------------------------

    async def _check_limit_orders(
        self,
        master_id: int,
        follower: dict,
        *,
        order_map: dict[int, dict[int, dict]],
        api_sem: asyncio.Semaphore,
    ) -> None:
        terminal_id = follower["terminal_id"]
        my_orders = order_map.get(terminal_id)
        follower_sides = _parse_follower_sides(follower)

        async def _emit_with_fw_validation(new_desyncs: list[dict]) -> None:
            """Смержить новые десинки с валидными fill_watcher записями из слота.

            missing_stops fw-записи валидируются через SLOW слот — единственный
            авторитет по стопам (реальный API).
            - SLOW слот отсутствует (None)  → SLOW ещё не запускался, сохраняем fw-запись.
            - SLOW слот = []                → SLOW запустился, ничего не нашёл;
                                            позиция закрыта или стоп вернулся — дропаем.
            - SLOW слот содержит missing_stops для этого (coin, side) → подтверждаем.
            """
            slot_key = _DESYNC_TIER_SLOT_KEY.format(
                tier="medium", terminal_id=terminal_id, master_id=master_id
            )
            slow_slot_key = _DESYNC_TIER_SLOT_KEY.format(
                tier="slow", terminal_id=terminal_id, master_id=master_id
            )
            try:
                existing_raw, slow_raw = await asyncio.gather(
                    self.redis.get(slot_key),
                    self.redis.get(slow_slot_key),
                )
            except Exception as exc:
                log.warning(
                    "medium_fw_slot_validate_error",
                    master_id=master_id,
                    terminal_id=terminal_id,
                    error=str(exc),
                )
                await self._emit_tier_result(
                    master_id,
                    terminal_id,
                    tier="medium",
                    desyncs=new_desyncs,
                    preserve_fw_sources=False,
                )
                return

            # SLOW слот: None = не запускался, b"[]" = запускался и чисто.
            slow_known = slow_raw is not None
            slow_confirmed_stops: set[tuple[str | None, str | None]] = set()
            if slow_known and slow_raw and slow_raw != b"[]":
                try:
                    for d in orjson.loads(slow_raw):
                        if d.get("type") == "missing_stops":
                            slow_confirmed_stops.add((d.get("coin"), d.get("side")))
                except Exception:
                    pass

            if existing_raw:
                try:
                    existing_slot: list[dict] = orjson.loads(existing_raw)
                    for d in existing_slot:
                        if d.get("source") != "fill_watcher":
                            continue

                        if d.get("type") == "missing_stops" and slow_known:
                            # Defer to SLOW: если SLOW запустился и не подтвердил
                            # (coin, side) — позиция закрыта, стоп больше не актуален.
                            if (d.get("coin"), d.get("side")) not in slow_confirmed_stops:
                                log.info(
                                    "fw_missing_stops_cleared_by_slow",
                                    master_id=master_id,
                                    terminal_id=terminal_id,
                                    coin=d.get("coin"),
                                    side=d.get("side"),
                                )
                                continue

                        new_desyncs.append(d)
                except Exception as exc:
                    log.warning(
                        "medium_fw_slot_validate_error",
                        master_id=master_id,
                        terminal_id=terminal_id,
                        error=str(exc),
                    )

            await self._emit_tier_result(
                master_id,
                terminal_id,
                tier="medium",
                desyncs=new_desyncs,
                preserve_fw_sources=False,
            )

        if not my_orders:
            await _emit_with_fw_validation([])
            return

        desyncs: list[dict] = []

        async with self._medium_api_sem, api_sem:
            try:
                platform = follower.get("platform", "hyperliquid")
                platform_config = follower.get("platform_config") or {}
                client = self.exchange_pool.get(platform, platform_config)
                open_orders = await asyncio.wait_for(
                    client.get_open_orders(follower["wallet_address"]),
                    timeout=10,
                )
                open_oids: set[int] = {o["oid"] for o in open_orders}
            except Exception as exc:
                log.warning(
                    "medium_order_check_failed",
                    terminal_id=terminal_id,
                    master_id=master_id,
                    error=str(exc),
                )
                await self._refresh_tier_slot_ttl("medium", master_id, terminal_id)
                return

            now = time.time()
            for master_oid, meta in my_orders.items():
                follower_oid = meta["follower_oid"]
                coin = meta.get("coin")
                side = meta.get("side")
                position_side = meta.get("position_side")

                stored_at = meta.get("stored_at")
                if stored_at and (now - stored_at) < _ORDER_GRACE_PERIOD_S:
                    continue
                if stored_at and (now - stored_at) > _ORDER_MAP_MAX_AGE_S:
                    log.warning(
                        "stale_order_map_entry",
                        master_id=master_id,
                        terminal_id=terminal_id,
                        master_oid=master_oid,
                        coin=coin,
                        age_h=round((now - stored_at) / 3600, 1),
                    )
                    continue

                if follower_oid not in open_oids:
                    if meta.get("is_reduce_only") and position_side:
                        ps_key = "long" if position_side == "long" else "short"
                        if follower_sides.get(coin, {}).get(ps_key, Decimal(0)) < _MIN_POSITION_SIZE:
                            continue
                    desyncs.append({
                        "type": "missing_order",
                        "master_oid": master_oid,
                        "follower_oid": follower_oid,
                        "coin": coin,
                        "side": side,
                        "position_side": position_side,
                        "is_reduce_only": meta.get("is_reduce_only", False),
                        "reason": "removed",
                    })

        await _emit_with_fw_validation(desyncs)

    # ------------------------------------------------------------------
    # SLOW: TP/SL stop checks (full frontendOpenOrders audit)
    # ------------------------------------------------------------------

    async def _check_stops(
            self,
            master_id: int,
            follower: dict,
            *,
            order_map: dict[int, dict[int, dict]],
            api_sem: asyncio.Semaphore,
    ) -> None:
        terminal_id = follower["terminal_id"]
        my_orders = order_map.get(terminal_id)

        if not my_orders:
            follower_sides = _parse_follower_sides(follower)
            master_positions = await self._get_master_positions(master_id)

            # Если у мастера нет открытых позиций — кэш фоловера не важен
            if not master_positions:
                await self._emit_tier_result(master_id, terminal_id, tier="slow", desyncs=[])
                return

            # У мастера есть позиция — нужна верификация через API
            # даже если кэш фоловера пустой (мог устареть)
            async with self._slow_api_sem, api_sem:
                try:
                    client = self.exchange_pool.get(
                        follower.get("platform", "hyperliquid"),
                        follower.get("platform_config") or {}
                    )
                    real_state = await asyncio.wait_for(
                        client.get_clearinghouse_state(follower["wallet_address"]),
                        timeout=10,
                    )
                    real_sides = _parse_real_sides_from_state(real_state)
                except Exception as exc:
                    log.warning("slow_position_verify_failed",
                                terminal_id=terminal_id, error=str(exc))
                    await self._refresh_tier_slot_ttl("slow", master_id, terminal_id)
                    return

            # Сверяем реальное состояние фоловера с мастером
            desyncs: list[dict] = []
            _zero = {"long": Decimal(0), "short": Decimal(0)}
            for coin, m in master_positions.items():
                for ps in ("long", "short"):
                    msz = m[ps]
                    if msz >= _MIN_POSITION_SIZE:
                        real_sz = real_sides.get(coin, _zero)[ps]
                        if real_sz < _MIN_POSITION_SIZE:
                            desyncs.append({
                                "type": "missing_position",
                                "coin": coin,
                                "side": ps,
                                "master_size": str(msz),
                                "follower_size": "0",
                                "source": "slow_verified",
                            })

            # Если кэш расходится с реальностью — обновить
            if real_sides != (follower_sides or {}):
                asyncio.create_task(
                    self._update_follower_position_cache_from_state(
                        master_id, follower, real_state
                    ),
                    name=f"pos_cache_update_{master_id}_{terminal_id}",
                )
                self._dirty_pairs.add((master_id, terminal_id))

            await self._emit_tier_result(master_id, terminal_id, tier="slow", desyncs=desyncs)
            return

        platform = follower.get("platform", "hyperliquid")
        platform_config = follower.get("platform_config") or {}
        client = self.exchange_pool.get(platform, platform_config)

        # ── Round-trip 1: получить открытые ордера ───────────────────────────
        async with self._slow_api_sem, api_sem:
            try:
                open_orders = await asyncio.wait_for(
                    client.get_frontend_open_orders(follower["wallet_address"]),
                    timeout=10,
                )
                open_oids: set[int] = {o["oid"] for o in open_orders}
            except Exception as exc:
                log.warning(
                    "slow_stop_check_failed",
                    terminal_id=terminal_id,
                    master_id=master_id,
                    error=str(exc),
                )
                await self._refresh_tier_slot_ttl("slow", master_id, terminal_id)
                return

        # ── Первый проход: найти пропавшие ордера ────────────────────────────
        now = time.time()
        missing_oids: list[tuple[int, dict]] = []
        for master_oid, meta in my_orders.items():
            follower_oid = meta["follower_oid"]
            stored_at = meta.get("stored_at")
            if stored_at and (now - stored_at) < _ORDER_GRACE_PERIOD_S:
                continue
            if stored_at and (now - stored_at) > _ORDER_MAP_MAX_AGE_S:
                log.warning(
                    "stale_stop_map_entry",
                    terminal_id=terminal_id,
                    master_id=master_id,
                    master_oid=master_oid,
                    coin=meta.get("coin"),
                    age_h=round((now - stored_at) / 3600, 1),
                )
                continue
            if follower_oid not in open_oids:
                missing_oids.append((master_oid, meta))

        if not missing_oids:
            # Все стопы на месте — второй API вызов не нужен
            await self._emit_tier_result(master_id, terminal_id, tier="slow", desyncs=[])
            return

        # ── Round-trip 2: реальные позиции — только если есть пропавшие ордера
        # Нужно отличить "стоп пропал при живой позиции" от "позиция закрыта вручную"
        follower_sides = _parse_follower_sides(follower)  # fallback — кэш
        async with self._slow_api_sem, api_sem:
            try:
                real_state = await asyncio.wait_for(
                    client.get_clearinghouse_state(follower["wallet_address"]),
                    timeout=10,
                )
                real_sides: dict[str, dict[str, Decimal]] = {}
                for pos_entry in real_state.get("assetPositions", []) or []:
                    position = pos_entry.get("position") or {}
                    coin = position.get("coin")
                    szi_raw = position.get("szi", "0")
                    if not coin:
                        continue
                    try:
                        sz = Decimal(str(szi_raw or "0"))
                        abs_sz = sz.copy_abs()
                        if abs_sz < _MIN_POSITION_SIZE:
                            continue
                        entry = real_sides.setdefault(
                            coin, {"long": Decimal(0), "short": Decimal(0)}
                        )
                        if sz > 0:
                            entry["long"] = abs_sz
                        else:
                            entry["short"] = abs_sz
                    except Exception:
                        pass

                cached_sides = _parse_follower_sides(follower)
                if real_sides != cached_sides:
                    log.info(
                        "slow_tier_position_cache_stale",
                        terminal_id=terminal_id,
                        master_id=master_id,
                        cached_coins=sorted(cached_sides),
                        real_coins=sorted(real_sides),
                    )
                    asyncio.create_task(
                        self._update_follower_position_cache_from_state(
                            master_id, follower, real_state
                        ),
                        name=f"pos_cache_update_{master_id}_{terminal_id}",
                    )
                follower_sides = real_sides
            except Exception as exc:
                log.warning(
                    "slow_position_fetch_failed",
                    terminal_id=terminal_id,
                    master_id=master_id,
                    error=str(exc),
                )
                # Продолжаем с кэшем — результат менее точный но не теряем цикл

        # ── Второй проход: классифицировать пропавшие ордера ─────────────────
        missing_stops: dict[tuple[str, str], dict] = {}
        missing_positions: dict[tuple[str, str], dict] = {}

        for master_oid, meta in missing_oids:
            coin = meta.get("coin")
            tpsl = meta.get("tpsl")
            position_side = meta.get("position_side")

            if not position_side:
                log.warning(
                    "missing_position_side_in_meta",
                    terminal_id=terminal_id,
                    master_id=master_id,
                    master_oid=master_oid,
                )
                continue

            ps_key = "long" if position_side == "long" else "short"
            follower_has_position = (
                    follower_sides.get(coin or "", {}).get(ps_key, Decimal(0))
                    >= _MIN_POSITION_SIZE
            )

            if not follower_has_position:
                # Сбрасываем мемоизацию чтобы FAST на следующем цикле
                # не использовал устаревший _parsed_sides
                follower.pop("_parsed_sides", None)
                # Триггернуть немедленную проверку через event-driven путь
                self._dirty_pairs.add((master_id, terminal_id))
                # Позиция закрыта вручную — стопы исчезли как следствие.
                # Эмитим missing_position; FAST подхватит после обновления кэша.
                mp_key = (coin, position_side)
                if mp_key not in missing_positions:
                    missing_positions[mp_key] = {
                        "type": "missing_position",
                        "coin": coin,
                        "side": position_side,
                        "master_size": "unknown",
                        "follower_size": "0",
                        "source": "slow_inferred",
                    }
                continue

            key = (coin, position_side)
            entry = missing_stops.setdefault(key, {"stops": [], "missing_types": set()})
            entry["stops"].append({
                "master_oid": master_oid,
                "follower_oid": meta["follower_oid"],
                "stop_type": tpsl.upper() if tpsl else "UNKNOWN",
                "master_price": meta.get("price"),
                "reason": "removed",
            })
            entry["missing_types"].add(tpsl.upper() if tpsl else "UNKNOWN")

        desyncs: list[dict] = []
        for (coin, pos_side), entry in missing_stops.items():
            desyncs.append({
                "type": "missing_stops",
                "coin": coin,
                "side": pos_side,
                "missing_types": sorted(entry["missing_types"]),
                "stops": entry["stops"],
            })

        # missing_position добавляем только если нет missing_stops для той же пары
        # (missing_stops приоритетнее — позиция жива, просто стопы пропали)
        existing_stop_keys = {
            (d["coin"], d["side"]) for d in desyncs if d["type"] == "missing_stops"
        }
        for (coin, pos_side), mp_entry in missing_positions.items():
            if (coin, pos_side) not in existing_stop_keys:
                desyncs.append(mp_entry)

        await self._emit_tier_result(master_id, terminal_id, tier="slow", desyncs=desyncs)


    async def _update_follower_position_cache_from_state(
            self, master_id: int, follower: dict, state: dict
    ) -> None:
        """Обновить position_sizes в Redis-кэше из уже полученного clearinghouse state.

        Вызывается фоновой задачей из _check_stops когда реальные позиции
        расходятся с кэшем — чтобы FAST tier на следующей итерации увидел
        актуальное состояние без лишнего API вызова.
        """
        terminal_id = follower["terminal_id"]
        position_sizes: dict[str, str] = {}
        for pos_entry in state.get("assetPositions", []) or []:
            position = pos_entry.get("position") or {}
            coin = position.get("coin")
            szi = position.get("szi", "0")
            if coin:
                position_sizes[coin] = str(szi)

        followers_key = f"{_FOLLOWERS_PREFIX}{master_id}"
        raw = await self.redis.hget(followers_key, str(terminal_id))
        if not raw:
            return

        try:
            cached: dict = orjson.loads(raw)
            cached["position_sizes"] = position_sizes
            cached.pop("_parsed_sides", None)  # сбросить мемоизацию
            await self.redis.hset(followers_key, str(terminal_id), orjson.dumps(cached))
            log.info(
                "follower_pos_cache_updated_from_slow",
                terminal_id=terminal_id,
                master_id=master_id,
                coins=list(position_sizes),
            )
        except Exception as exc:
            log.warning(
                "pos_cache_update_failed",
                terminal_id=terminal_id,
                master_id=master_id,
                error=str(exc),
            )

    # ------------------------------------------------------------------
    # Tier result merge + persistence
    # ------------------------------------------------------------------

    async def _emit_tier_result(
        self,
        master_id: int,
        terminal_id: int,
        tier: str,
        desyncs: list[dict],
        use_streak: bool = False,
        preserve_fw_sources: bool = False,
    ) -> None:
        """Merge this tier's findings into the combined desync state.

        Uses _LUA_TIER_MERGE to atomically write this tier's slot and read
        all three slots in one RTT — no per-pair asyncio.Lock needed.

        Tier classification (per pair):
          known        — slot present → use it
          degraded     — slot missing AND tier heartbeat dead → ignore
                         tier; auto-resolve based on surviving tiers
          indeterminate — slot missing but tier heartbeat alive → wait;
                         do not touch dashboard or DB

        use_streak=True applies the position debounce counter (FAST tier only).
        """
        # ── Streak debounce for position-level desyncs (FAST only) ─────────
        db_desyncs: list[dict] = list(desyncs)

        if use_streak and desyncs:
            _pos_types = {"missing_position", "unexpected_position", "size_mismatch"}
            pos_desyncs = [d for d in desyncs if d["type"] in _pos_types]
            other_desyncs = [d for d in desyncs if d["type"] not in _pos_types]

            streak_hash = _DESYNC_STREAK_HASH_KEY.format(
                terminal_id=terminal_id, master_id=master_id
            )
            streak_ttl = max(FAST_INTERVAL_S * _POSITION_DESYNC_MIN_STREAK * 3, 600)
            current_fields = {
                f"{d.get('coin', '')}:{d.get('side', '')}" for d in pos_desyncs
            }

            existing_raw = await self.redis.hkeys(streak_hash)
            stale_fields = [
                f.decode() if isinstance(f, bytes) else f
                for f in existing_raw
                if (f.decode() if isinstance(f, bytes) else f) not in current_fields
            ]

            pipe = self.redis.pipeline()
            for d in pos_desyncs:
                pipe.hincrby(streak_hash, f"{d.get('coin', '')}:{d.get('side', '')}", 1)
            for field in stale_fields:
                pipe.hdel(streak_hash, field)
            pipe.expire(streak_hash, streak_ttl)
            streak_results = await pipe.execute()

            db_desyncs = list(other_desyncs)
            for count, d in zip(streak_results[: len(pos_desyncs)], pos_desyncs):
                if count >= _POSITION_DESYNC_MIN_STREAK:
                    db_desyncs.append(d)
        elif use_streak and not desyncs:
            streak_hash = _DESYNC_STREAK_HASH_KEY.format(
                terminal_id=terminal_id, master_id=master_id
            )
            await self.redis.delete(streak_hash)

        # ── re-hydrate fill_watcher entries before slot write ──────
        if preserve_fw_sources and not desyncs:
            slot_key = _DESYNC_TIER_SLOT_KEY.format(
                tier=tier, terminal_id=terminal_id, master_id=master_id
            )
            # Для валидации missing_stops fw-записей читаем SLOW слот.
            # None  = SLOW ещё не запускался → сохраняем запись.
            # b"[]" = SLOW запустился, позиции/стопы не нашёл → дропаем.
            slow_slot_key = _DESYNC_TIER_SLOT_KEY.format(
                tier="slow", terminal_id=terminal_id, master_id=master_id
            )
            try:
                existing_raw, slow_raw = await asyncio.gather(
                    self.redis.get(slot_key),
                    self.redis.get(slow_slot_key),
                )
            except Exception as exc:
                log.warning(
                    "emit_tier_preserve_fw_read_error",
                    master_id=master_id, terminal_id=terminal_id,
                    tier=tier, error=str(exc),
                )
                existing_raw, slow_raw = None, None

            if existing_raw:
                slow_known = slow_raw is not None
                slow_confirmed_stops: set[tuple] = set()
                if slow_known and slow_raw and slow_raw != b"[]":
                    try:
                        for d in orjson.loads(slow_raw):
                            if d.get("type") == "missing_stops":
                                slow_confirmed_stops.add((d.get("coin"), d.get("side")))
                    except Exception:
                        pass

                fw_entries = []
                try:
                    for d in orjson.loads(existing_raw):
                        if d.get("source") != "fill_watcher":
                            continue
                        if d.get("type") == "missing_stops" and slow_known:
                            if (d.get("coin"), d.get("side")) not in slow_confirmed_stops:
                                log.info(
                                    "fw_missing_stops_cleared_by_slow",
                                    master_id=master_id,
                                    terminal_id=terminal_id,
                                    coin=d.get("coin"),
                                    side=d.get("side"),
                                )
                                continue
                        fw_entries.append(d)
                except Exception:
                    pass

                if fw_entries:
                    desyncs = fw_entries
                    db_desyncs = fw_entries

        # ── Atomic slot write + cross-tier read (one Lua RTT) ───────────────
        _tier_idx = {"fast": 0, "medium": 1, "slow": 2}[tier]
        tier_ttl = _TIER_SLOT_TTL_S.get(tier, 600)
        payload_for_slot = orjson.dumps(desyncs) if desyncs else b"[]"

        lua_result = await self.redis.eval(
            _LUA_TIER_MERGE,
            3,
            _DESYNC_TIER_SLOT_KEY.format(tier="fast",   terminal_id=terminal_id, master_id=master_id),
            _DESYNC_TIER_SLOT_KEY.format(tier="medium", terminal_id=terminal_id, master_id=master_id),
            _DESYNC_TIER_SLOT_KEY.format(tier="slow",   terminal_id=terminal_id, master_id=master_id),
            payload_for_slot, str(tier_ttl), str(_tier_idx),
        )

        # lua_result holds pre-write values; substitute our fresh payload for
        # this tier so classification sees the full current picture.
        tier_raws: list = list(lua_result)
        tier_raws[_tier_idx] = payload_for_slot

        # ── Classify each tier ────────────────────────────────────────────────
        health = await self._get_tier_health()
        tier_status: dict[str, str] = {}
        for t, raw in zip(("fast", "medium", "slow"), tier_raws):
            if raw is not None:
                tier_status[t] = "known"
            elif (
                not health.get(f"{t}_alive", True)
                and health.get(f"{t}_initialized", False)
            ):
                tier_status[t] = "degraded"
            else:
                tier_status[t] = "indeterminate"

        pair_key = (master_id, terminal_id)

        indeterminate_tiers = [t for t, s in tier_status.items() if s == "indeterminate"]
        if indeterminate_tiers:
            now_mono = time.monotonic()
            since = self._indeterminate_since.get(pair_key)
            if since is None:
                self._indeterminate_since[pair_key] = now_mono
                log.debug(
                    "terminal_desync_indeterminate",
                    master_id=master_id,
                    terminal_id=terminal_id,
                    tier=tier,
                    missing_tiers=indeterminate_tiers,
                )
                return
            stalled_s = now_mono - since
            if stalled_s < _INDETERMINATE_PROMOTE_S:
                log.debug(
                    "terminal_desync_indeterminate",
                    master_id=master_id,
                    terminal_id=terminal_id,
                    tier=tier,
                    missing_tiers=indeterminate_tiers,
                    stalled_s=round(stalled_s, 1),
                )
                return
            log.error(
                "terminal_desync_indeterminate_stall",
                master_id=master_id,
                terminal_id=terminal_id,
                tier=tier,
                stalled_s=round(stalled_s, 1),
                promoted_tiers=indeterminate_tiers,
            )
            del self._indeterminate_since[pair_key]
            for t in indeterminate_tiers:
                tier_status[t] = "degraded"

        self._indeterminate_since.pop(pair_key, None)

        degraded_tiers = [t for t, s in tier_status.items() if s == "degraded"]

        combined: list[dict] = []
        for t, raw in zip(("fast", "medium", "slow"), tier_raws):
            if tier_status[t] == "known" and raw:
                try:
                    combined.extend(orjson.loads(raw))
                except Exception:
                    pass

        db_eligible_keys = {
            (d.get("type"), d.get("coin"), d.get("side"))
            for d in db_desyncs
        }
        new_signature = _state_signature(combined, db_eligible_keys)
        prev_signature = self._last_state_signature.get(pair_key, "")

        if combined:
            redis_key = _DESYNC_REDIS_KEY.format(
                terminal_id=terminal_id, master_id=master_id
            )
            ts_key = _DESYNC_TS_KEY.format(
                terminal_id=terminal_id, master_id=master_id
            )
            now_ms = str(int(time.time() * 1000))
            payload = orjson.dumps(combined)
            try:
                await self.redis.eval(
                    _LUA_DESYNC_SET,
                    2,
                    redis_key,
                    ts_key,
                    payload,
                    now_ms,
                    str(_DESYNC_REDIS_TTL),
                )
            except Exception:
                await self.redis.set(redis_key, payload, ex=_DESYNC_REDIS_TTL)

            if new_signature != prev_signature:
                log.warning(
                    "terminal_desync_state_change",
                    master_id=master_id,
                    terminal_id=terminal_id,
                    tier=tier,
                    tier_count=len(desyncs),
                    total_count=len(combined),
                    types=sorted({d["type"] for d in combined}),
                    db_promoted=len(db_eligible_keys),
                    degraded_tiers=degraded_tiers or None,
                    prev_known=bool(prev_signature),
                )
                self._last_state_signature[pair_key] = new_signature
            else:
                log.debug(
                    "terminal_desync_persists",
                    master_id=master_id,
                    terminal_id=terminal_id,
                    tier=tier,
                    total_count=len(combined),
                )

            if db_desyncs:
                await self._emit_desyncs_db(master_id, terminal_id, db_desyncs)

        else:
            if degraded_tiers:
                log.error(
                    "terminal_desync_resolve_with_degraded_tiers",
                    master_id=master_id,
                    terminal_id=terminal_id,
                    degraded_tiers=degraded_tiers,
                )
                await self._soft_resolve(master_id, terminal_id)
            else:
                await self._resolve_desyncs(master_id, terminal_id)
            self._last_state_signature.pop(pair_key, None)

    # ------------------------------------------------------------------
    # Desync persistence (DB)
    # ------------------------------------------------------------------

    async def _commit_with_retry(
        self, session: Any, *, label: str, max_attempts: int = 3
    ) -> None:
        for attempt in range(max_attempts):
            try:
                await session.commit()
                return
            except OperationalError as exc:
                if attempt >= max_attempts - 1:
                    raise
                backoff = 0.05 * (2 ** attempt)
                log.warning(
                    "db_commit_transient_retry",
                    label=label,
                    attempt=attempt + 1,
                    backoff_s=backoff,
                    error=str(exc),
                )
                await session.rollback()
                await asyncio.sleep(backoff)

    async def _emit_desyncs_db(
        self,
        master_id: int,
        terminal_id: int,
        desyncs: list[dict],
    ) -> None:
        """Bulk-insert new desyncs; duplicates silently ignored via ON CONFLICT DO NOTHING.

        Requires partial unique index on terminal_desyncs:
          UNIQUE (terminal_id, master_id, desync_type, coin, position_side)
          WHERE resolved_at IS NULL
        """
        if not desyncs:
            return
        values = [
            {
                "terminal_id": terminal_id,
                "master_id": master_id,
                "desync_type": d["type"],
                "coin": d.get("coin"),
                # reconciliation-десинки хранят position_side в "position_side".
                # fill_watcher-десинки хранят его в "side" (long/short).
                # Никогда не брать ордерный "side" (A/B) как position_side.
                "position_side": d.get("position_side") or d.get("side"),
                "detail": d,
            }
            for d in desyncs
        ]
        stmt = pg_insert(TerminalDesync).values(values).on_conflict_do_nothing(
            index_elements=[
                "terminal_id", "master_id", "desync_type", "coin", "position_side"
            ],
            index_where=TerminalDesync.resolved_at.is_(None),
        )
        async with self._db_sem:
            async with self.session_factory() as session:
                try:
                    await session.execute(stmt)
                    await self._commit_with_retry(session, label="emit_desyncs")
                except Exception as exc:
                    await session.rollback()
                    log.error(
                        "reconcile_db_write_error",
                        terminal_id=terminal_id,
                        master_id=master_id,
                        error=str(exc),
                    )

    async def _batch_resolve_desyncs(
        self,
        master_id: int,
        terminal_ids: list[int],
    ) -> None:
        """Batch-update resolved_at for all clean pairs in one UPDATE + one Redis pipeline."""
        if not terminal_ids:
            return
        async with self._db_sem:
            async with self.session_factory() as session:
                try:
                    result = await session.execute(
                        update(TerminalDesync)
                        .where(
                            TerminalDesync.master_id == master_id,
                            TerminalDesync.terminal_id.in_(terminal_ids),
                            TerminalDesync.resolved_at.is_(None),
                        )
                        .values(
                            resolved_at=datetime.now(timezone.utc),
                            auto_resolved=True,
                        )
                    )
                    await self._commit_with_retry(session, label="batch_resolve")
                    if result.rowcount:
                        log.info(
                            "terminal_desyncs_batch_resolved",
                            master_id=master_id,
                            rows_resolved=result.rowcount,
                            terminal_count=len(terminal_ids),
                        )
                except Exception as exc:
                    await session.rollback()
                    log.error(
                        "batch_resolve_error",
                        master_id=master_id,
                        terminal_count=len(terminal_ids),
                        error=str(exc),
                    )
        pipe = self.redis.pipeline()
        for tid in terminal_ids:
            pipe.delete(
                _DESYNC_REDIS_KEY.format(terminal_id=tid, master_id=master_id),
                _DESYNC_TS_KEY.format(terminal_id=tid, master_id=master_id),
                _DESYNC_STREAK_HASH_KEY.format(terminal_id=tid, master_id=master_id),
            )
        try:
            await pipe.execute()
        except Exception as exc:
            log.warning("batch_resolve_redis_error", master_id=master_id, error=str(exc))

    async def _batch_soft_resolve(
        self,
        master_id: int,
        terminal_ids: list[int],
    ) -> None:
        """Delete Redis desync keys for all degraded-tier clean pairs — no DB write."""
        if not terminal_ids:
            return
        pipe = self.redis.pipeline()
        for tid in terminal_ids:
            pipe.delete(
                _DESYNC_REDIS_KEY.format(terminal_id=tid, master_id=master_id),
                _DESYNC_TS_KEY.format(terminal_id=tid, master_id=master_id),
                _DESYNC_STREAK_HASH_KEY.format(terminal_id=tid, master_id=master_id),
            )
        try:
            await pipe.execute()
        except Exception as exc:
            log.warning("batch_soft_resolve_redis_error", master_id=master_id, error=str(exc))
        log.info(
            "terminal_desyncs_batch_soft_resolved",
            master_id=master_id,
            terminal_count=len(terminal_ids),
        )

    async def _soft_resolve(self, master_id: int, terminal_id: int) -> None:
        """Delete Redis desync display keys without updating the DB.

        Used when combined is empty but one or more tiers are degraded, so we
        cannot confirm the terminal is genuinely clean. Clears the dashboard
        entry to reduce noise while preserving open DB records for audit.
        """
        redis_key = _DESYNC_REDIS_KEY.format(
            terminal_id=terminal_id, master_id=master_id
        )
        ts_key = _DESYNC_TS_KEY.format(
            terminal_id=terminal_id, master_id=master_id
        )
        streak_hash = _DESYNC_STREAK_HASH_KEY.format(
            terminal_id=terminal_id, master_id=master_id
        )
        try:
            await self.redis.delete(redis_key, ts_key, streak_hash)
        except Exception as exc:
            log.warning(
                "soft_resolve_redis_error",
                terminal_id=terminal_id,
                master_id=master_id,
                error=str(exc),
            )
        log.info(
            "terminal_desync_soft_resolved",
            master_id=master_id,
            terminal_id=terminal_id,
        )

    async def _resolve_desyncs(self, master_id: int, terminal_id: int) -> None:
        redis_key = _DESYNC_REDIS_KEY.format(
            terminal_id=terminal_id, master_id=master_id
        )
        ts_key = _DESYNC_TS_KEY.format(
            terminal_id=terminal_id, master_id=master_id
        )
        streak_hash = _DESYNC_STREAK_HASH_KEY.format(
            terminal_id=terminal_id, master_id=master_id
        )
        async with self._db_sem:
            async with self.session_factory() as session:
                try:
                    open_id = await session.scalar(
                        select(TerminalDesync.id).where(
                            TerminalDesync.terminal_id == terminal_id,
                            TerminalDesync.master_id == master_id,
                            TerminalDesync.resolved_at.is_(None),
                        ).limit(1)
                    )
                    if not open_id:
                        await self.redis.delete(redis_key, ts_key, streak_hash)
                        return
                    await session.execute(
                        update(TerminalDesync)
                        .where(
                            TerminalDesync.terminal_id == terminal_id,
                            TerminalDesync.master_id == master_id,
                            TerminalDesync.resolved_at.is_(None),
                        )
                        .values(
                            resolved_at=datetime.now(timezone.utc),
                            auto_resolved=True,
                        )
                    )
                    await self._commit_with_retry(session, label="resolve_desyncs")
                    await self.redis.delete(redis_key, ts_key, streak_hash)
                    log.info(
                        "terminal_desync_resolved",
                        master_id=master_id,
                        terminal_id=terminal_id,
                    )
                except Exception as exc:
                    await session.rollback()
                    log.error(
                        "reconcile_resolve_error",
                        terminal_id=terminal_id,
                        master_id=master_id,
                        error=str(exc),
                    )

    # ------------------------------------------------------------------
    # Redis helpers
    # ------------------------------------------------------------------

    async def _get_active_master_ids(self) -> list[int]:
        """Return the active master id list owned by this shard.

        Source of truth is PostgreSQL (`SELECT id FROM masters WHERE status='active'`),
        not a Redis SCAN — avoids touching the keyspace and is correct even if
        a master row exists without `followers:master:*` populated yet.  Cached
        for `_MASTER_IDS_CACHE_TTL_S` seconds to amortise across the FAST /
        MEDIUM / SLOW loops.
        """
        now = time.monotonic()
        if (
            self._master_ids_cache
            and (now - self._master_ids_cached_at) < _MASTER_IDS_CACHE_TTL_S
        ):
            return list(self._master_ids_cache)

        try:
            async with self.session_factory() as session:
                rows = await session.execute(
                    select(Master.id).where(Master.status == "active")
                )
                master_ids = [r[0] for r in rows.all()]
        except Exception as exc:
            log.error("master_ids_db_read_failed", error=str(exc))
            # Fall back to the previous cached value rather than returning [],
            # which would skip the whole reconciliation cycle.
            return list(self._master_ids_cache)

        deduped = [mid for mid in master_ids if self._owns(mid)]
        self._master_ids_cache = deduped
        self._master_ids_cached_at = now
        return list(deduped)

    async def _get_followers(self, master_id: int) -> list[dict]:
        raw = await self.redis.hgetall(f"{_FOLLOWERS_PREFIX}{master_id}")
        if not raw:
            return []
        followers: list[dict] = []
        for tid_bytes, data_bytes in raw.items():
            try:
                follower = orjson.loads(data_bytes)
                tid = (
                    tid_bytes.decode()
                    if isinstance(tid_bytes, (bytes, bytearray))
                    else str(tid_bytes)
                )
                follower["terminal_id"] = int(tid)
                followers.append(follower)
            except Exception:
                continue
        return followers

    async def _get_master_positions(
        self, master_id: int
    ) -> dict[str, dict[str, Decimal]]:
        key = _POSITIONS_KEY.format(master_id=master_id)
        raw = await self.redis.hgetall(key)
        result: dict[str, dict[str, Decimal]] = {}
        for field_b, val_b in raw.items():
            field = field_b.decode() if isinstance(field_b, bytes) else field_b
            val = val_b.decode() if isinstance(val_b, bytes) else val_b
            try:
                if ":" in field:
                    coin, ps = field.rsplit(":", 1)
                    if ps not in ("B", "S"):
                        continue
                    sz = Decimal(val)
                    if sz > 0:
                        entry = result.setdefault(
                            coin, {"long": Decimal(0), "short": Decimal(0)}
                        )
                        if ps == "B":
                            entry["long"] = sz
                        else:
                            entry["short"] = sz
                else:
                    side, sz_str = val.split(":", 1)
                    sz = Decimal(sz_str)
                    if sz > 0:
                        entry = result.setdefault(
                            field, {"long": Decimal(0), "short": Decimal(0)}
                        )
                        if side == "B":
                            entry["long"] += sz
                        elif side == "S":
                            entry["short"] += sz
            except Exception:
                pass
        return result

def _parse_real_sides_from_state(state: dict) -> dict[str, dict[str, Decimal]]:
    real_sides: dict[str, dict[str, Decimal]] = {}
    for pos_entry in state.get("assetPositions", []) or []:
        position = pos_entry.get("position") or {}
        coin = position.get("coin")
        szi_raw = position.get("szi", "0")
        if not coin:
            continue
        try:
            sz = Decimal(str(szi_raw or "0"))
            abs_sz = sz.copy_abs()
            if abs_sz < _MIN_POSITION_SIZE:
                continue
            entry = real_sides.setdefault(coin, {"long": Decimal(0), "short": Decimal(0)})
            if sz > 0:
                entry["long"] = abs_sz
            else:
                entry["short"] = abs_sz
        except Exception:
            pass
    return real_sides