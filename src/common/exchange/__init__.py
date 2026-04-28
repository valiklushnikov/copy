"""Exchange abstraction layer.

Import from this package to get the public API:

    from src.common.exchange import ExchangeClient, ExchangeClientPool

Platform registration happens here at import time, so the registry is
populated before any component tries to create a client.
"""

from src.common.exchange.asterdex import AsterDexExchangeClient
from src.common.exchange.base import ExchangeClient
from src.common.exchange.hyperliquid import HyperliquidExchangeClient
from src.common.exchange.pool import ExchangeClientPool
from src.common.exchange.registry import create, register, registered_platforms

register("hyperliquid", HyperliquidExchangeClient)
register("asterdex", AsterDexExchangeClient)

__all__ = [
    "ExchangeClient",
    "ExchangeClientPool",
    "HyperliquidExchangeClient",
    "AsterDexExchangeClient",
    "create",
    "register",
    "registered_platforms",
]
