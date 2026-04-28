"""Exchange client pool — one instance per (platform, base_url) pair.

:class:`ExchangeClientPool` is the single point of client creation.
Callers obtain a client with :meth:`get` and the pool caches instances
so HTTP connection pools are reused across requests.
"""

from __future__ import annotations

from typing import Any

import structlog

from src.common.exchange.base import ExchangeClient
from src.common.exchange.registry import create

log = structlog.get_logger(__name__)


class ExchangeClientPool:
    """Lazy, keyed cache of :class:`ExchangeClient` instances."""

    def __init__(self) -> None:
        self._clients: dict[str, ExchangeClient] = {}

    def get(
        self,
        platform: str,
        config: dict[str, Any] | None = None,
    ) -> ExchangeClient:
        """Return (or create) the client for ``platform``.

        ``config`` may carry ``base_url`` or other constructor kwargs
        stored in ``Terminal.platform_config``.
        """
        cfg = config or {}
        base = cfg.get("base_url", "default")
        # For AsterDex each terminal has unique credentials — key by signer so
        # different terminals never share the same client instance.
        signer = cfg.get("signer", "")
        key = f"{platform}:{base}:{signer}" if signer else f"{platform}:{base}"
        if key not in self._clients:
            self._clients[key] = create(platform, **cfg)
            log.info("exchange_client_created", platform=platform, key=key)
        return self._clients[key]

    async def close_all(self) -> None:
        """Close every pooled client and clear the cache."""
        for key, client in list(self._clients.items()):
            try:
                await client.close()
            except Exception as exc:
                log.error("client_close_error", key=key, error=str(exc))
        self._clients.clear()
