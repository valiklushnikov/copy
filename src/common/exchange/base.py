"""Abstract base class for all exchange clients.

Every supported exchange (Hyperliquid, AsterDex, …) provides a concrete
implementation of :class:`ExchangeClient`.  The rest of the system
(BalancePoller, ResultConsumer, TaskExecutor) talks exclusively to this
interface, which keeps exchange-specific details isolated.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class ExchangeClient(ABC):
    """Unified async interface for any supported exchange."""

    # ------------------------------------------------------------------
    # Info / read-only
    # ------------------------------------------------------------------

    @abstractmethod
    async def get_clearinghouse_state(self, address: str) -> dict[str, Any]:
        """Account state: balance, positions, margin summary."""
        ...

    @abstractmethod
    async def get_open_orders(self, address: str) -> list[dict[str, Any]]:
        """Open orders (lightweight)."""
        ...

    @abstractmethod
    async def get_frontend_open_orders(self, address: str) -> list[dict[str, Any]]:
        """Open orders with full detail (trigger price, tpsl type, etc.)."""
        ...

    @abstractmethod
    async def get_user_fills_by_time(
        self, address: str, start_time_ms: int
    ) -> list[dict[str, Any]]:
        """Fills for ``address`` since ``start_time_ms`` (Unix ms)."""
        ...

    @abstractmethod
    async def get_meta(self) -> dict[str, Any]:
        """Instrument universe metadata (asset index, sz_decimals, leverage)."""
        ...

    async def get_all_mids(self) -> dict[str, str]:
        """Return ``{coin: mid_price_string}`` for every listed market.

        The default returns an empty dict so that exchange adapters that
        don't support this endpoint can be used without implementing it.
        """
        return {}

    async def get_spot_balance(self, address: str) -> str | None:
        """Return USDC spot balance as a string, or None if not applicable.

        Hyperliquid has a unified account where perp balance may be zero
        but funds sit in spot USDC. Other platforms handle this differently;
        the default implementation returns None (no spot fallback).
        """
        return None

    # ------------------------------------------------------------------
    # Exchange / write
    # ------------------------------------------------------------------

    @abstractmethod
    async def place_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Submit a pre-signed order payload."""
        ...

    @abstractmethod
    async def cancel_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Submit a pre-signed cancel payload."""
        ...

    @abstractmethod
    async def update_leverage(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Submit a pre-signed leverage update payload."""
        ...

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @abstractmethod
    async def close(self) -> None:
        """Release underlying HTTP connections."""
        ...

    async def __aenter__(self) -> ExchangeClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.close()
