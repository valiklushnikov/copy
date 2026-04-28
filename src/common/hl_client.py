"""Async HTTP client for the Hyperliquid REST API.

The client is intentionally thin — it ships pre-signed payloads to
``/exchange`` and decoded queries to ``/info``. Signing lives in
:mod:`src.common.signer`; the caller is responsible for constructing
and signing exchange payloads before handing them off.

Use as an async context manager::

    async with HyperliquidClient() as client:
        meta = await client.get_meta()
        positions = await client.get_clearinghouse_state(address)
"""

from __future__ import annotations

import re
import time
from types import TracebackType
from typing import Any

import httpx
import orjson
import structlog

from src.common.rate_limiter import (
    RateLimiter,
    exchange_weight,
    get_default_limiter,
    info_weight,
)

DEFAULT_BASE_URL = "https://api.hyperliquid.xyz"
DEFAULT_TIMEOUT = 10.0
_ETH_ADDRESS_RE = re.compile(r'^0x[0-9a-f]{40}$')

log = structlog.get_logger(__name__)


class HyperliquidClient:
    """Thin async wrapper over the Hyperliquid REST endpoints."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        self.base_url = base_url
        self._client = httpx.AsyncClient(
            base_url=base_url,
            http2=True,
            timeout=DEFAULT_TIMEOUT,
            limits=httpx.Limits(
                max_connections=100,
                max_keepalive_connections=20,
            ),
            headers={"Content-Type": "application/json"},
        )
        self._rate_limiter = rate_limiter or get_default_limiter()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> HyperliquidClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    # ------------------------------------------------------------------
    # Internal POST helpers
    # ------------------------------------------------------------------

    async def _post(self, path: str, body: dict[str, Any]) -> Any:
        encoded = orjson.dumps(body)
        started = time.perf_counter()
        response = await self._client.post(path, content=encoded)
        elapsed_ms = (time.perf_counter() - started) * 1000
        log.debug(
            "hl_request",
            path=path,
            status=response.status_code,
            elapsed_ms=round(elapsed_ms, 2),
        )
        if response.is_error:
            # Логируем тело до raise — иначе потеряем детали от HL
            try:
                error_body = orjson.loads(response.content)
            except Exception:
                error_body = response.text
            log.error(
                "hl_request_error",
                path=path,
                status=response.status_code,
                body=error_body,
                request_body=orjson.loads(encoded),  # что отправили
            )
        response.raise_for_status()
        return orjson.loads(response.content)

    async def _post_info(self, body: dict[str, Any]) -> Any:
        weight = info_weight(body)
        return await self._rate_limiter.run(
            weight=weight,
            coro_factory=lambda: self._post("/info", body),
            label=f"info:{body.get('type', 'unknown')}",
        )

    async def _post_exchange(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._rate_limiter.run(
            weight=exchange_weight(),
            coro_factory=lambda: self._post("/exchange", payload),
            label="exchange",
        )

    # ------------------------------------------------------------------
    # INFO endpoints (read-only, unsigned)
    # ------------------------------------------------------------------

    def _validate_address(self, address: str, context: str = "") -> str:
        normalized = (address or "").lower().strip()
        if not _ETH_ADDRESS_RE.match(normalized):
            raise ValueError(
                f"Invalid wallet address{f' ({context})' if context else ''}: {address!r}"
            )
        return normalized

    async def get_meta(self) -> dict[str, Any]:
        """Return the perp universe metadata."""
        return await self._post_info({"type": "meta"})

    async def get_all_mids(self) -> dict[str, str]:
        """Return ``{coin: mid_price_string}`` for every listed market."""
        return await self._post_info({"type": "allMids"})

    async def get_clearinghouse_state(self, address: str) -> dict[str, Any]:
        """Return perp account state (margin, positions, withdrawable) for ``address``."""
        return await self._post_info({
            "type": "clearinghouseState",
            "user": self._validate_address(address, "clearinghouseState"),
        })

    async def get_open_orders(self, address: str) -> list[dict[str, Any]]:
        """Return the open orders for ``address``."""
        return await self._post_info({
            "type": "openOrders",
            "user": self._validate_address(address, "openOrders"),
        })

    async def get_frontend_open_orders(self, address: str) -> list[dict[str, Any]]:
        return await self._post_info({
            "type": "frontendOpenOrders",
            "user": self._validate_address(address, "frontendOpenOrders"),
        })

    async def get_user_fills(self, address: str) -> list[dict[str, Any]]:
        """Return the most recent fills for ``address``."""
        return await self._post_info({
            "type": "userFills",
            "user": self._validate_address(address, "userFills"),
        })

    async def get_user_fills_by_time(
        self, address: str, start_time_ms: int
    ) -> list[dict[str, Any]]:
        """Return fills for ``address`` since ``start_time_ms`` (Unix ms)."""
        return await self._post_info({
            "type": "userFillsByTime",
            "user": self._validate_address(address, "userFillsByTime"),
            "startTime": start_time_ms,
        })

    # ------------------------------------------------------------------
    # EXCHANGE endpoints (signed; payload is built+signed by the caller)
    # ------------------------------------------------------------------

    async def place_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST a pre-signed order payload to ``/exchange``."""
        return await self._post_exchange(payload)

    async def cancel_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST a pre-signed cancel payload to ``/exchange``."""
        return await self._post_exchange(payload)

    async def update_leverage(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST a pre-signed updateLeverage payload to ``/exchange``."""
        return await self._post_exchange(payload)
