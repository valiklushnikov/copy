"""SQLAlchemy 2.0 models for the CopyTrade database.

All time columns are timezone-aware (``TIMESTAMP WITH TIME ZONE``) and
default to ``now()`` server-side. Money/quantity columns use
``NUMERIC(20, 8)`` unless a different precision is explicitly required
(e.g. ``masters.profit`` is ``NUMERIC(10, 4)``).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------


class Base(DeclarativeBase):
    """Declarative base for all CopyTrade ORM models."""


# ---------------------------------------------------------------------------
# 1. users
# ---------------------------------------------------------------------------


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)  # "admin" / "trader"
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active"
    )  # "active" / "disabled"
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ---------------------------------------------------------------------------
# 2. masters
# ---------------------------------------------------------------------------


class Master(Base):
    __tablename__ = "masters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    wallet_address: Mapped[str] = mapped_column(String(42), nullable=False)
    agent_address: Mapped[str] = mapped_column(String(42), nullable=False)
    agent_key_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    agent_key_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active"
    )  # "active" / "disabled"
    deposit: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    leverage: Mapped[int] = mapped_column(Integer, nullable=False)
    profit: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False)


# ---------------------------------------------------------------------------
# 3. boxes
# ---------------------------------------------------------------------------


class Box(Base):
    __tablename__ = "boxes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    token: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active"
    )  # "active" / "disabled"
    slots: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Default exchange platform for new terminals in this box.
    default_platform: Mapped[str] = mapped_column(
        String(32), nullable=False, default="hyperliquid", server_default="hyperliquid"
    )


# ---------------------------------------------------------------------------
# 4. box_masters
# ---------------------------------------------------------------------------


class BoxMaster(Base):
    __tablename__ = "box_masters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    box_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("boxes.id"), nullable=False
    )
    master_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("masters.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active"
    )  # "active" / "disabled"

    __table_args__ = (
        UniqueConstraint("box_id", "master_id", name="uq_box_masters_box_master"),
    )


# ---------------------------------------------------------------------------
# 5. terminals
# ---------------------------------------------------------------------------


class Terminal(Base):
    __tablename__ = "terminals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    box_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("boxes.id"), nullable=False
    )
    master_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("masters.id"), nullable=False
    )
    wallet_address: Mapped[str] = mapped_column(String(42), nullable=False)
    agent_address: Mapped[str] = mapped_column(String(42), nullable=False)
    agent_key_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    agent_key_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    subscription_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active"
    )  # "active" / "disabled" / "error"
    amount: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    ratio: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    balance: Mapped[Decimal] = mapped_column(
        Numeric(20, 8), nullable=False, default=Decimal("0")
    )
    margin_used: Mapped[Decimal] = mapped_column(
        Numeric(20, 8), nullable=False, default=Decimal("0")
    )
    # Exchange platform this terminal executes on.
    # Master always stays on Hyperliquid; terminals can use any platform.
    platform: Mapped[str] = mapped_column(
        String(32), nullable=False, default="hyperliquid", server_default="hyperliquid"
    )
    # Platform-specific constructor kwargs (e.g. {"base_url": "https://..."}).
    platform_config: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_balance_update: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        Index(
            "idx_terminals_status",
            "status",
            postgresql_where=text("status = 'active'"),
        ),
        Index("idx_terminals_master", "master_id"),
        Index("idx_terminals_box", "box_id"),
    )


# ---------------------------------------------------------------------------
# 6. master_orders
# ---------------------------------------------------------------------------


class MasterOrder(Base):
    __tablename__ = "master_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    master_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("masters.id"), nullable=False
    )
    tid: Mapped[int] = mapped_column(BigInteger, nullable=False)
    oid: Mapped[int] = mapped_column(BigInteger, nullable=False)
    coin: Mapped[str] = mapped_column(String(20), nullable=False)
    side: Mapped[str] = mapped_column(String(1), nullable=False)  # "B" / "A"
    direction: Mapped[str] = mapped_column(
        String(20), nullable=False
    )  # "Open Long" / "Close Long" / "Open Short" / "Close Short"
    size: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    leverage: Mapped[int | None] = mapped_column(Integer, nullable=True)
    start_position: Mapped[Decimal] = mapped_column(
        Numeric(20, 8), nullable=False, default=Decimal("0")
    )
    closed_pnl: Mapped[Decimal] = mapped_column(
        Numeric(20, 8), nullable=False, default=Decimal("0")
    )
    fee: Mapped[Decimal] = mapped_column(
        Numeric(20, 8), nullable=False, default=Decimal("0")
    )
    fee_token: Mapped[str] = mapped_column(String(10), nullable=False, default="USDC")
    hash: Mapped[str | None] = mapped_column(String(66), nullable=True)
    hl_time: Mapped[int] = mapped_column(BigInteger, nullable=False)
    crossed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Groups multiple fills that belong to the same logical position
    # (same coin, opened → maybe added → eventually closed). Set by the
    # coordinator when consuming user fills from the WS stream.
    position_group: Mapped[str | None] = mapped_column(
        String(50), nullable=True, index=True
    )
    # "market" | "limit" | "tp" | "sl" — null for rows predating this column
    order_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    trade_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("master_trades.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("master_id", "tid", name="uq_master_orders_master_tid"),
    )


# ---------------------------------------------------------------------------
# 7. terminal_orders
# ---------------------------------------------------------------------------


class TerminalOrder(Base):
    __tablename__ = "terminal_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    master_order_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("master_orders.id"), nullable=True
    )
    terminal_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("terminals.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False
    )  # "filled" / "failed" / "skipped"
    coin: Mapped[str] = mapped_column(String(20), nullable=False)
    side: Mapped[str] = mapped_column(String(1), nullable=False)
    direction: Mapped[str] = mapped_column(String(20), nullable=False)
    size: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    filled_size: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    master_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    leverage: Mapped[int | None] = mapped_column(Integer, nullable=True)
    slippage_bps: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    fee: Mapped[Decimal] = mapped_column(
        Numeric(20, 8), nullable=False, default=Decimal("0")
    )
    closed_pnl: Mapped[Decimal] = mapped_column(
        Numeric(20, 8), nullable=False, default=Decimal("0")
    )
    hl_order_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    hash: Mapped[str | None] = mapped_column(String(66), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    trade_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("master_trades.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "idx_terminal_orders_terminal_time",
            "terminal_id",
            text("created_at DESC"),
        ),
        Index("idx_terminal_orders_master_order", "master_order_id"),
    )


# ---------------------------------------------------------------------------
# 8. instruments
# ---------------------------------------------------------------------------


class Instrument(Base):
    __tablename__ = "instruments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    coin: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    asset_index: Mapped[int] = mapped_column(Integer, nullable=False)
    sz_decimals: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    max_leverage: Mapped[int] = mapped_column(Integer, nullable=False, default=20)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active"
    )  # "active" / "disabled"


# ---------------------------------------------------------------------------
# 9. master_instruments — which pairs each master is allowed to trade
# ---------------------------------------------------------------------------


class MasterInstrument(Base):
    __tablename__ = "master_instruments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    master_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("masters.id"), nullable=False
    )
    instrument_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("instruments.id"), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "master_id", "instrument_id", name="uq_master_instruments_master_instrument"
        ),
    )


# ---------------------------------------------------------------------------
# 10. master_trades — active trading sessions (one per coin+side in hedge mode)
# ---------------------------------------------------------------------------


class MasterTrade(Base):
    __tablename__ = "master_trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    master_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("masters.id"), nullable=False
    )
    coin: Mapped[str] = mapped_column(String(20), nullable=False)
    side: Mapped[str] = mapped_column(String(5), nullable=False)  # "long" | "short"
    status: Mapped[str] = mapped_column(
        String(10), nullable=False, default="active"
    )  # "active" | "closed"
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("idx_master_trades_master_active", "master_id", "status"),
        Index("idx_master_trades_lookup", "master_id", "coin", "side", "status"),
    )


# ---------------------------------------------------------------------------
# 11. terminal_desyncs — follower state drift from master expectations
# ---------------------------------------------------------------------------


class TerminalDesync(Base):
    __tablename__ = "terminal_desyncs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    terminal_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("terminals.id"), nullable=False
    )
    master_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("masters.id"), nullable=False
    )
    # "missing_position" | "unexpected_position" | "size_mismatch" | "missing_stops" | "missing_order"
    desync_type: Mapped[str] = mapped_column(String(32), nullable=False)
    coin: Mapped[str | None] = mapped_column(String(20), nullable=True)
    position_side: Mapped[str | None] = mapped_column(String(5), nullable=True)  # "long" | "short"
    detail: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    auto_resolved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    __table_args__ = (
        Index("idx_terminal_desyncs_terminal_time", "terminal_id", "detected_at"),
        Index(
            "idx_terminal_desyncs_active",
            "terminal_id",
            "master_id",
            postgresql_where=text("resolved_at IS NULL"),
        ),
    )
