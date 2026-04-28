"""Sliding-window rate limiter for Hyperliquid REST API.

Hyperliquid documents a per-IP budget of 1200 weight per minute on the
``/info`` endpoint family. Every weighted call deducts from the budget;
when the budget is exhausted the API responds with HTTP 429 and a small
``Retry-After`` window.

The :class:`RateLimiter` here is a process-wide async-safe gate that:

  * tracks weight consumed in a sliding 60-second window,
  * blocks the caller until enough weight is freed before issuing a call
    that would exceed the budget,
  * exposes :meth:`run` which executes a coroutine factory under the gate
    with bounded exponential-backoff retries on 429 / transient errors.

Usage from an HTTP layer::

    limiter = RateLimiter()
    body = await limiter.run(
        weight=2,
        coro_factory=lambda: client.post("/info", ...),
    )

The limiter never raises by itself — it either returns the coroutine's
result or re-raises the underlying exception once retries are exhausted.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import httpx
import structlog

log = structlog.get_logger(__name__)

# Hyperliquid rate limit: 1200 weight per minute per IP.
_RATE_LIMIT_WINDOW = 60.0
_RATE_LIMIT_MAX_WEIGHT = 1200
_MAX_RETRIES = 4
_RETRY_BASE_DELAY = 0.5  # seconds; doubles each attempt

T = TypeVar("T")


class RateLimitExceeded(Exception):
    """Raised when retries are exhausted on persistent 429 / overload."""


class RateLimiter:
    """Sliding-window weighted limiter shared by every Hyperliquid call.

    The limiter is intentionally process-local: a single instance per
    coordinator / worker process is enough because the Hyperliquid budget
    is enforced per source IP, which in turn matches one process when
    egress IP is not pooled. Cross-process coordination requires moving
    the deque into Redis — out of scope for the current single-IP setup.
    """

    def __init__(
        self,
        window_s: float = _RATE_LIMIT_WINDOW,
        max_weight: int = _RATE_LIMIT_MAX_WEIGHT,
        max_retries: int = _MAX_RETRIES,
        retry_base_delay: float = _RETRY_BASE_DELAY,
    ) -> None:
        self._window_s = window_s
        self._max_weight = max_weight
        self._max_retries = max_retries
        self._retry_base_delay = retry_base_delay
        # (timestamp, weight) for every charged call still inside the window.
        self._events: deque[tuple[float, int]] = deque()
        self._weight_in_window = 0
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._wake.set()

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def current_weight(self) -> int:
        """Best-effort snapshot of weight consumed in the current window."""
        self._evict(time.monotonic())
        return self._weight_in_window

    # ------------------------------------------------------------------
    # Acquire / release
    # ------------------------------------------------------------------

    def _evict(self, now: float) -> None:
        cutoff = now - self._window_s
        while self._events and self._events[0][0] < cutoff:
            _ts, w = self._events.popleft()
            self._weight_in_window -= w
        if self._weight_in_window < 0:
            # Defensive: shouldn't happen, but never let it underflow.
            self._weight_in_window = 0

    async def acquire(self, weight: int) -> None:
        """Block until ``weight`` units fit inside the current window."""
        if weight <= 0:
            return
        if weight > self._max_weight:
            raise ValueError(
                f"weight={weight} exceeds max_weight={self._max_weight}"
            )

        while True:
            async with self._lock:
                now = time.monotonic()
                self._evict(now)
                if self._weight_in_window + weight <= self._max_weight:
                    self._events.append((now, weight))
                    self._weight_in_window += weight
                    return
                # Sleep until the oldest event ages out — at that point
                # there is guaranteed headroom for at least that event's
                # weight. Recomputed under lock so wake-ups are precise.
                oldest_ts, _oldest_w = self._events[0]
                sleep_s = max(0.0, self._window_s - (now - oldest_ts))
            log.debug(
                "rate_limit_wait",
                weight_requested=weight,
                weight_in_window=self._weight_in_window,
                max_weight=self._max_weight,
                sleep_s=round(sleep_s, 3),
            )
            await asyncio.sleep(sleep_s + 0.01)

    # ------------------------------------------------------------------
    # Public — executes a coroutine factory under the limiter with retry
    # ------------------------------------------------------------------

    async def run(
        self,
        weight: int,
        coro_factory: Callable[[], Awaitable[T]],
        *,
        label: str = "hl_call",
    ) -> T:
        """Charge ``weight`` then execute the coroutine, retrying on 429.

        ``coro_factory`` must build a fresh awaitable on every invocation
        (a coroutine cannot be re-awaited). On 429 we sleep
        ``Retry-After`` seconds (or exponential backoff if the header is
        missing) and try again, up to ``max_retries`` times.
        """
        last_exc: BaseException | None = None
        for attempt in range(self._max_retries + 1):
            await self.acquire(weight)
            try:
                return await coro_factory()
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status == 429:
                    retry_after = self._parse_retry_after(exc.response)
                    backoff = retry_after if retry_after is not None else (
                        self._retry_base_delay * (2 ** attempt)
                    )
                    log.warning(
                        "rate_limit_429",
                        label=label,
                        attempt=attempt + 1,
                        backoff_s=round(backoff, 2),
                        retry_after=retry_after,
                    )
                    last_exc = exc
                    if attempt < self._max_retries:
                        await asyncio.sleep(backoff)
                        continue
                    raise RateLimitExceeded(
                        f"{label}: 429 after {self._max_retries + 1} attempts"
                    ) from exc
                raise
            except (httpx.TransportError, asyncio.TimeoutError) as exc:
                backoff = self._retry_base_delay * (2 ** attempt)
                log.warning(
                    "hl_transient_error",
                    label=label,
                    attempt=attempt + 1,
                    backoff_s=round(backoff, 2),
                    error=str(exc),
                )
                last_exc = exc
                if attempt < self._max_retries:
                    await asyncio.sleep(backoff)
                    continue
                raise

        # Unreachable — loop either returns or raises.
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("rate_limiter.run exited without result")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_retry_after(response: httpx.Response) -> float | None:
        raw = response.headers.get("retry-after")
        if not raw:
            return None
        try:
            return max(0.0, float(raw))
        except ValueError:
            return None


# ---------------------------------------------------------------------------
# Per-endpoint weight table
# ---------------------------------------------------------------------------
# Hyperliquid documents weights per info request type. Conservative defaults
# are used where the docs are silent so the limiter errs on the safe side.

_INFO_WEIGHTS: dict[str, int] = {
    "meta": 20,
    "allMids": 2,
    "clearinghouseState": 2,
    "openOrders": 2,
    "frontendOpenOrders": 20,
    "userFills": 20,
    "userFillsByTime": 20,
    "spotClearinghouseState": 2,
}

# /exchange and other unknown endpoints share a single conservative weight.
_EXCHANGE_WEIGHT = 1
_DEFAULT_INFO_WEIGHT = 20


def info_weight(body: dict[str, Any]) -> int:
    """Return the documented weight for an /info request body."""
    req_type = body.get("type") if isinstance(body, dict) else None
    if isinstance(req_type, str):
        return _INFO_WEIGHTS.get(req_type, _DEFAULT_INFO_WEIGHT)
    return _DEFAULT_INFO_WEIGHT


def exchange_weight() -> int:
    return _EXCHANGE_WEIGHT


# Module-level singleton for use across the process. Components that need
# their own budget (rare — e.g. tests) can construct a fresh RateLimiter().
_default_limiter: RateLimiter | None = None


def get_default_limiter() -> RateLimiter:
    """Return the process-wide :class:`RateLimiter` singleton."""
    global _default_limiter
    if _default_limiter is None:
        _default_limiter = RateLimiter()
    return _default_limiter


def configure_default_limiter(
    *,
    window_s: float = _RATE_LIMIT_WINDOW,
    max_weight: int = _RATE_LIMIT_MAX_WEIGHT,
    max_retries: int = _MAX_RETRIES,
    retry_base_delay: float = _RETRY_BASE_DELAY,
) -> RateLimiter:
    """Replace the process-wide singleton with a fresh limiter.

    Call this once during process startup (after :func:`get_settings`)
    so every :class:`HyperliquidClient` constructed afterwards picks up
    the configured budget. Safe to call before any HTTP traffic; do not
    call after components have already cached the limiter, otherwise the
    old budget remains in use for those callers.
    """
    global _default_limiter
    _default_limiter = RateLimiter(
        window_s=window_s,
        max_weight=max_weight,
        max_retries=max_retries,
        retry_base_delay=retry_base_delay,
    )
    return _default_limiter
