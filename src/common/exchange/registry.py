"""Exchange platform registry.

Use :func:`register` to add a new platform, then :func:`create` to
instantiate it anywhere in the system.
"""

from __future__ import annotations

from typing import Any

from src.common.exchange.base import ExchangeClient

_REGISTRY: dict[str, type[ExchangeClient]] = {}


def register(name: str, cls: type[ExchangeClient]) -> None:
    """Register an exchange client class under ``name``."""
    _REGISTRY[name] = cls


def create(platform: str, **kwargs: Any) -> ExchangeClient:
    """Instantiate the client for ``platform`` with optional ``kwargs``."""
    cls = _REGISTRY.get(platform)
    if cls is None:
        available = list(_REGISTRY)
        raise ValueError(
            f"Unknown platform {platform!r}. Available: {available}"
        )
    return cls(**kwargs)


def registered_platforms() -> list[str]:
    """Return all registered platform names."""
    return list(_REGISTRY)
