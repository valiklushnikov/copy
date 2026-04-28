"""Hyperliquid adapter — thin wrapper around :class:`HyperliquidClient`.

All calls are delegated directly to the underlying client so there is no
duplication of HTTP logic.  The spot-balance fallback is implemented here
because it is Hyperliquid-specific.
"""

from __future__ import annotations

from typing import Any

import structlog

from src.common.exchange.base import ExchangeClient
from src.common.hl_client import DEFAULT_BASE_URL, HyperliquidClient

log = structlog.get_logger(__name__)


class HyperliquidExchangeClient(ExchangeClient):
    """ExchangeClient adapter for Hyperliquid."""

    def __init__(self, base_url: str = DEFAULT_BASE_URL) -> None:
        self._client = HyperliquidClient(base_url)

    # ------------------------------------------------------------------
    # Info
    # ------------------------------------------------------------------

    async def get_clearinghouse_state(self, address: str) -> dict[str, Any]:
        return await self._client.get_clearinghouse_state(address)

    async def get_open_orders(self, address: str) -> list[dict[str, Any]]:
        return await self._client.get_open_orders(address)

    async def get_frontend_open_orders(self, address: str) -> list[dict[str, Any]]:
        return await self._client.get_frontend_open_orders(address)

    async def get_user_fills_by_time(
        self, address: str, start_time_ms: int
    ) -> list[dict[str, Any]]:
        return await self._client.get_user_fills_by_time(address, start_time_ms)

    async def get_meta(self) -> dict[str, Any]:
        return await self._client.get_meta()

    async def get_all_mids(self) -> dict[str, str]:
        return await self._client.get_all_mids()

    async def get_spot_balance(self, address: str) -> str | None:
        """Return spot USDC balance — Hyperliquid unified-account fallback."""
        try:
            spot_state = await self._client._post_info({
                "type": "spotClearinghouseState",
                "user": address,
            })
            balances = spot_state.get("balances", [])
            usdc = next((b for b in balances if b["coin"] == "USDC"), None)
            if usdc:
                return str(usdc["total"])
        except Exception as exc:
            log.error("spot_balance_error", address=address, error=str(exc))
        return None

    # ------------------------------------------------------------------
    # Exchange
    # ------------------------------------------------------------------

    async def place_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._client.place_order(payload)

    async def cancel_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._client.cancel_order(payload)

    async def update_leverage(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._client.update_leverage(payload)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def close(self) -> None:
        await self._client.close()
