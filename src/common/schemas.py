"""Pydantic schemas for Redis tasks/results, HL parsing, and FastAPI responses.

Layout:

* :class:`HyperliquidFill` — incoming fill from the user-fills WS channel.
* :class:`CopyTask` — coordinator → worker job (sent through Redis).
* :class:`CopyResult` — worker → coordinator outcome (sent through Redis).
* :class:`TerminalResponse`, :class:`TradeResponse`,
  :class:`MasterStrategyResponse`, :class:`TradesSyncResponse`,
  :class:`PaginatedResponse` — FastAPI response models.
* :func:`task_to_bytes` / :func:`task_from_bytes` and the result
  counterparts — orjson-based serialization helpers for Redis.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import orjson
from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# 1. Hyperliquid fill (WebSocket payload)
# ---------------------------------------------------------------------------


class HyperliquidFill(BaseModel):
    """A single ``fill`` entry from the Hyperliquid ``userFills`` WS channel.

    All numeric fields stay as strings because Hyperliquid sends them as
    such — preserving the wire format avoids float precision loss.
    """

    model_config = ConfigDict(populate_by_name=True)

    coin: str
    px: str  # price (string, HL convention)
    sz: str  # size (string)
    side: str  # "B" / "A"
    time: int  # timestamp ms
    start_position: str = Field(alias="startPosition")
    dir: str  # "Open Long" / "Close Long" / "Open Short" / "Close Short"
    closed_pnl: str = Field(alias="closedPnl")
    hash: str
    oid: int
    crossed: bool
    fee: str
    fee_token: str = Field(alias="feeToken")
    tid: int
    twap_id: int | None = Field(default=None, alias="twapId")


# ---------------------------------------------------------------------------
# 2. CopyTask — coordinator → worker
# ---------------------------------------------------------------------------


class CopyTask(BaseModel):
    """Job sent from the coordinator to a worker over Redis."""

    # Master order context
    master_order_id: int
    coin: str
    side: str  # "B" / "A"
    direction: str  # "Open Long" / "Close Long" / ...
    master_price: str
    master_size: str
    leverage: int

    # Terminal (follower) context
    terminal_id: int
    wallet_address: str
    agent_address: str
    agent_key_encrypted: str  # AES-encrypted; the worker decrypts
    amount: str  # allocated amount
    ratio: int
    balance: str
    margin_used: str

    # Instrument metadata
    asset_index: int  # universe index (BTC = 0)
    sz_decimals: int
    max_leverage: int

    # Exchange platform the terminal runs on
    platform: str = "hyperliquid"
    platform_config: dict | None = None  # extra constructor kwargs (e.g. base_url)

    # Execution control
    nonce: int  # pre-allocated by coordinator
    is_close: bool = False
    reduce_only: bool = False
    close_size: str | None = None  # set when partially closing

    # Order-type extensions (limit / trigger / cancel copies)
    master_id: int | None = None
    task_type: str = "market"          # "market" | "limit" | "trigger" | "cancel"
    limit_px: str | None = None
    trigger_px: str | None = None
    trigger_condition: str | None = None
    tpsl: str | None = None            # "tp" | "sl"
    is_position_tpsl: bool = False
    master_oid: int | None = None      # master's HL order id
    master_position_size: str | None = None
    follower_oid: int | None = None    # follower's HL oid (for cancel tasks)
    is_cross: bool = True


# ---------------------------------------------------------------------------
# 3. CopyResult — worker → coordinator
# ---------------------------------------------------------------------------


class CopyResult(BaseModel):
    """Outcome of executing a :class:`CopyTask`, sent back through Redis."""

    # Identifiers
    master_order_id: int
    terminal_id: int

    # Outcome
    status: str  # "filled" / "failed" / "skipped"
    coin: str
    side: str
    direction: str

    # Sizes & prices
    size: str | None = None
    filled_size: str | None = None
    price: str | None = None
    master_price: str
    leverage: int | None = None

    # Slippage
    slippage_bps: float | None = None

    # Fees & PnL
    fee: str = "0"
    closed_pnl: str = "0"

    # Hyperliquid response
    hl_order_id: int | None = None
    hash: str | None = None

    # Order tracking (populated for limit / trigger / cancel results)
    master_id: int | None = None
    task_type: str = "market"
    master_oid: int | None = None
    tpsl: str | None = None  # "tp" | "sl" — set for trigger orders
    reduce_only: bool = False

    # Error info
    error_code: str | None = None  # "insufficient_margin" / "leverage_mismatch" / ...
    error_message: str | None = None

    # Timing
    latency_ms: int | None = None

    # Fill enrichment context — populated only for filled market orders so
    # FillEnricher can fetch fee/closed_pnl from the exchange after the fact.
    wallet_address: str | None = None
    agent_address: str | None = None
    agent_key_encrypted: str | None = None
    platform: str = "hyperliquid"
    platform_config: dict | None = None
    start_time_ms: int | None = None


# ---------------------------------------------------------------------------
# 4. FastAPI response models
# ---------------------------------------------------------------------------


class TerminalResponse(BaseModel):
    """Public view of a follower terminal."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    box_id: int
    master_id: int
    wallet_address: str
    agent_address: str
    status: str
    amount: str
    ratio: int
    balance: str
    margin_used: str
    error_count: int
    last_error: str | None = None
    last_balance_update: datetime | None = None
    created_at: datetime


class TradeResponse(BaseModel):
    """Public view of a single copied trade (terminal_orders row)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    master_order_id: int
    terminal_id: int
    status: str
    coin: str
    side: str
    direction: str
    size: str | None = None
    filled_size: str | None = None
    price: str | None = None
    master_price: str | None = None
    leverage: int | None = None
    slippage_bps: float | None = None
    fee: str
    closed_pnl: str
    error_code: str | None = None
    error_message: str | None = None
    latency_ms: int | None = None
    created_at: datetime


class MasterStrategyResponse(BaseModel):
    """Public view of a master strategy."""

    id: int
    name: str
    status: str
    deposit: str
    leverage: int
    profit: str


class TradesSyncResponse(BaseModel):
    """Cursor-paginated trade sync response for boxes."""

    trades: list[TradeResponse]
    next_cursor: int
    has_more: bool


class PaginatedResponse(BaseModel):
    """Generic page-based pagination wrapper."""

    page: int
    per_page: int
    total: int
    items: list[Any]


# ---------------------------------------------------------------------------
# 5. Serialization helpers (used for Redis transport)
# ---------------------------------------------------------------------------


def task_to_bytes(task: CopyTask) -> bytes:
    """Serialize a :class:`CopyTask` for Redis storage."""
    return orjson.dumps(task.model_dump())


def task_from_bytes(data: bytes) -> CopyTask:
    """Deserialize a :class:`CopyTask` from Redis."""
    return CopyTask.model_validate(orjson.loads(data))


def result_to_bytes(result: CopyResult) -> bytes:
    """Serialize a :class:`CopyResult` for Redis storage."""
    return orjson.dumps(result.model_dump())


def result_from_bytes(data: bytes) -> CopyResult:
    """Deserialize a :class:`CopyResult` from Redis."""
    return CopyResult.model_validate(orjson.loads(data))


# ---------------------------------------------------------------------------
# 6. FillEnrichTask — coordinator → FillEnricher (via Redis)
# ---------------------------------------------------------------------------


class FillEnrichTask(BaseModel):
    """Task to backfill fee/closed_pnl for a filled TerminalOrder row.

    Pushed to ``copy:fills:pending`` by :class:`ResultConsumer` right after
    the TerminalOrder is committed.  :class:`FillEnricher` pops these tasks,
    fetches the matching fill from the exchange, and patches the DB row.
    Retried with exponential backoff when the fill isn't visible yet.
    """

    terminal_order_id: int
    wallet_address: str
    agent_address: str
    agent_key_encrypted: str
    platform: str = "hyperliquid"
    platform_config: dict | None = None
    hl_order_id: int
    coin: str
    start_time_ms: int
    attempt: int = 0
    next_try_ms: int  # Unix ms — don't process before this timestamp


def enrich_task_to_bytes(task: FillEnrichTask) -> bytes:
    """Serialize a :class:`FillEnrichTask` for Redis storage."""
    return orjson.dumps(task.model_dump())


def enrich_task_from_bytes(data: bytes) -> FillEnrichTask:
    """Deserialize a :class:`FillEnrichTask` from Redis."""
    return FillEnrichTask.model_validate(orjson.loads(data))
