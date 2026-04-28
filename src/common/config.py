"""Application configuration loaded from environment variables.

Uses :class:`pydantic.BaseModel` plus :mod:`python-dotenv` rather than
``pydantic-settings`` because the latter is not part of the project
dependency set. The behavior is equivalent: :func:`get_settings` reads the
``.env`` file, then constructs a validated :class:`Settings` instance from
``os.environ``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"

_VALID_NETWORKS = ("mainnet", "testnet")
_TRUTHY = {"1", "true", "yes", "on", "y", "t"}
_FALSY = {"0", "false", "no", "off", "n", "f", ""}

_HL_BASE_URLS = {
    "mainnet": "https://api.hyperliquid.xyz",
    "testnet": "https://api.hyperliquid-testnet.xyz",
}
_HL_WS_URLS = {
    "mainnet": "wss://api.hyperliquid.xyz/ws",
    "testnet": "wss://api.hyperliquid-testnet.xyz/ws",
}


def _to_bool(value: Any) -> bool:
    """Coerce a string env-var value into a ``bool``."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in _TRUTHY:
            return True
        if lowered in _FALSY:
            return False
        raise ValueError(f"Cannot interpret {value!r} as a boolean")
    return bool(value)


class Settings(BaseModel):
    """Validated application settings."""

    model_config = ConfigDict(
        extra="ignore",
        env_file=".env",
        env_file_encoding="utf-8",
    )

    # Hyperliquid
    hyperliquid_network: str = "mainnet"
    mock_mode: bool = False

    # PostgreSQL
    database_url: str = "postgresql+asyncpg://copytrade:copytrade@postgres:5432/copytrade"

    # Redis
    redis_url: str = "redis://valkey:6379/0"

    # Encryption
    encryption_key: str = "" or os.environ.get("ENCRYPTION_KEY", "")

    # API
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    jwt_secret: str

    # Worker
    worker_concurrency: int = 100
    worker_id: str = "worker-1"

    # Coordinator
    result_batch_size: int = 500
    balance_poll_interval: int = 300
    cache_sync_interval: int = 60
    slippage_bps: int = 50

    # Price monitor: hold market-open tasks until price returns to range
    price_monitor_window: int = 300          # max wait in seconds
    price_monitor_check_interval: int = 5    # poll interval in seconds
    price_monitor_max_deviation_bps: int = 50  # same tolerance as slippage

    # Reconciliation: detect follower desync from master state
    reconciliation_interval: int = 120  # seconds between full passes

    # Hyperliquid rate limiter (per-IP weight budget)
    hl_rate_limit_window: float = 60.0
    hl_rate_limit_max_weight: int = 1200
    hl_rate_limit_max_retries: int = 4
    hl_rate_limit_retry_base_delay: float = 0.5

    @field_validator("hyperliquid_network")
    @classmethod
    def _validate_network(cls, value: str) -> str:
        if value not in _VALID_NETWORKS:
            raise ValueError(
                f"hyperliquid_network must be one of {_VALID_NETWORKS}, got {value!r}"
            )
        return value

    @field_validator("encryption_key")
    @classmethod
    def _validate_encryption_key(cls, value: str) -> str:
        if len(value) != 64:
            raise ValueError(
                f"encryption_key must be exactly 64 hex characters, got length {len(value)}"
            )
        try:
            int(value, 16)
        except ValueError as exc:
            raise ValueError("encryption_key must contain only hex characters") from exc
        return value

    @property
    def hl_base_url(self) -> str:
        """Return the Hyperliquid REST base URL for the configured network."""
        return _HL_BASE_URLS[self.hyperliquid_network]

    @property
    def hl_ws_url(self) -> str:
        """Return the Hyperliquid websocket URL for the configured network."""
        return _HL_WS_URLS[self.hyperliquid_network]


def _build_kwargs_from_env() -> dict[str, Any]:
    """Collect Settings constructor kwargs from ``os.environ``.

    Required fields raise ``KeyError`` when missing so that misconfiguration
    fails loudly at startup.
    """
    kwargs: dict[str, Any] = {
        "database_url": os.environ["DATABASE_URL"],
        "redis_url": os.environ["REDIS_URL"],
        "encryption_key": os.environ["ENCRYPTION_KEY"],
        "jwt_secret": os.environ["JWT_SECRET"],
    }

    optional_str = {
        "hyperliquid_network": "HYPERLIQUID_NETWORK",
        "api_host": "API_HOST",
        "worker_id": "WORKER_ID",
    }
    for field, env_key in optional_str.items():
        if env_key in os.environ:
            kwargs[field] = os.environ[env_key]

    optional_int = {
        "api_port": "API_PORT",
        "worker_concurrency": "WORKER_CONCURRENCY",
        "result_batch_size": "RESULT_BATCH_SIZE",
        "balance_poll_interval": "BALANCE_POLL_INTERVAL",
        "cache_sync_interval": "CACHE_SYNC_INTERVAL",
        "slippage_bps": "SLIPPAGE_BPS",
        "price_monitor_window": "PRICE_MONITOR_WINDOW",
        "price_monitor_check_interval": "PRICE_MONITOR_CHECK_INTERVAL",
        "price_monitor_max_deviation_bps": "PRICE_MONITOR_MAX_DEVIATION_BPS",
        "reconciliation_interval": "RECONCILIATION_INTERVAL",
        "hl_rate_limit_max_weight": "HL_RATE_LIMIT_MAX_WEIGHT",
        "hl_rate_limit_max_retries": "HL_RATE_LIMIT_MAX_RETRIES",
    }
    for field, env_key in optional_int.items():
        if env_key in os.environ:
            kwargs[field] = int(os.environ[env_key])

    optional_float = {
        "hl_rate_limit_window": "HL_RATE_LIMIT_WINDOW",
        "hl_rate_limit_retry_base_delay": "HL_RATE_LIMIT_RETRY_BASE_DELAY",
    }
    for field, env_key in optional_float.items():
        if env_key in os.environ:
            kwargs[field] = float(os.environ[env_key])

    if "MOCK_MODE" in os.environ:
        kwargs["mock_mode"] = _to_bool(os.environ["MOCK_MODE"])

    return kwargs


def get_settings(env_file: str | os.PathLike[str] | None = None) -> Settings:
    """Load environment variables from ``.env`` and return a :class:`Settings`.

    Parameters
    ----------
    env_file:
        Optional path to an env file. When omitted, the project-root
        ``.env`` file is used if it exists.
    """
    target = Path(env_file) if env_file is not None else DEFAULT_ENV_FILE
    if target.is_file():
        load_dotenv(target, encoding="utf-8", override=False)

    return Settings(**_build_kwargs_from_env())
