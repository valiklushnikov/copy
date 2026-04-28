"""``/api/v1/trades/*`` — trade history for boxes and admins.

Consumers:

* **Box** pulls a cursor-based ``/sync`` (keyed on ``terminal_orders.id``)
  to keep a local copy in sync with the coordinator's writes. ``/terminal/{id}``
  gives a paginated view of one terminal's history.
* **Admin** uses ``/`` for a filterable view of every follower trade
  and ``/master`` for the raw master-side order stream.

Response shapes use plain dicts built by :func:`_trade_dict` and
:func:`_master_trade_dict` so we control the exact string encoding of
``Decimal`` fields — Pydantic v2 would otherwise need explicit
validators for ``Decimal → str`` coercion.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_current_box, get_current_user, get_db, require_admin
from src.common.models import (
    Box,
    Master,
    MasterOrder,
    Terminal,
    TerminalOrder,
    User,
)

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/v1/trades", tags=["trades"])


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------


def _trade_dict(order: TerminalOrder) -> dict[str, Any]:
    """Convert a :class:`TerminalOrder` row to a wire-safe dict."""
    return {
        "id": order.id,
        "master_order_id": order.master_order_id,
        "terminal_id": order.terminal_id,
        "status": order.status,
        "coin": order.coin,
        "side": order.side,
        "direction": order.direction,
        "size": str(order.size) if order.size is not None else None,
        "filled_size": (
            str(order.filled_size) if order.filled_size is not None else None
        ),
        "price": str(order.price) if order.price is not None else None,
        "master_price": (
            str(order.master_price) if order.master_price is not None else None
        ),
        "leverage": order.leverage,
        "slippage_bps": (
            float(order.slippage_bps) if order.slippage_bps is not None else None
        ),
        "fee": str(order.fee),
        "closed_pnl": str(order.closed_pnl),
        "hl_order_id": order.hl_order_id,
        "hash": order.hash,
        "error_code": order.error_code,
        "error_message": order.error_message,
        "latency_ms": order.latency_ms,
        "created_at": (
            order.created_at.isoformat() if order.created_at else None
        ),
    }


async def _enrich_cancel_items(
    items: list[dict[str, Any]], db: AsyncSession
) -> None:
    """For cancel records that have hl_order_id stored, look up the original
    TP/SL/limit order and attach cancelled_direction, cancelled_size,
    cancelled_master_price so the frontend can show what was cancelled."""
    from sqlalchemy import and_, or_

    cancel_pairs = [
        (d["terminal_id"], d["hl_order_id"])
        for d in items
        if d.get("direction") == "cancel" and d.get("hl_order_id") is not None
    ]
    orig_map: dict[tuple[int, int], Any] = {}
    if cancel_pairs:
        orig_stmt = (
            select(
                TerminalOrder.terminal_id,
                TerminalOrder.hl_order_id,
                TerminalOrder.direction,
                TerminalOrder.size,
                TerminalOrder.master_price,
            )
            .where(
                TerminalOrder.direction.in_(["tp", "sl", "limit"]),
                or_(
                    *[
                        and_(
                            TerminalOrder.terminal_id == tid,
                            TerminalOrder.hl_order_id == oid,
                        )
                        for tid, oid in cancel_pairs
                    ]
                ),
            )
        )
        orig_rows = (await db.execute(orig_stmt)).all()
        orig_map = {(r.terminal_id, r.hl_order_id): r for r in orig_rows}

    for d in items:
        if d.get("direction") == "cancel" and d.get("hl_order_id") is not None:
            orig = orig_map.get((d["terminal_id"], d["hl_order_id"]))
            d["cancelled_direction"] = orig.direction if orig else None
            d["cancelled_size"] = (
                str(orig.size) if orig and orig.size is not None else None
            )
            d["cancelled_master_price"] = (
                str(orig.master_price)
                if orig and orig.master_price is not None
                else None
            )
        else:
            d["cancelled_direction"] = None
            d["cancelled_size"] = None
            d["cancelled_master_price"] = None


def _master_trade_dict(order: MasterOrder) -> dict[str, Any]:
    """Convert a :class:`MasterOrder` row to a wire-safe dict."""
    return {
        "id": order.id,
        "master_id": order.master_id,
        "tid": order.tid,
        "oid": order.oid,
        "coin": order.coin,
        "side": order.side,
        "direction": order.direction,
        "size": str(order.size),
        "price": str(order.price),
        "leverage": order.leverage,
        "start_position": str(order.start_position),
        "closed_pnl": str(order.closed_pnl),
        "fee": str(order.fee),
        "fee_token": order.fee_token,
        "hash": order.hash,
        "hl_time": order.hl_time,
        "crossed": order.crossed,
        "order_type": order.order_type,
        "created_at": (
            order.created_at.isoformat() if order.created_at else None
        ),
    }


# ---------------------------------------------------------------------------
# Box: cursor-based sync
# ---------------------------------------------------------------------------


@router.get("/sync")
async def sync_trades(
    since: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=500),
    box: Box = Depends(get_current_box),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return ``terminal_orders`` for this box with ``id > since``.

    ``next_cursor`` is the last ``id`` in the returned slice (or
    ``since`` if nothing came back). ``has_more`` is a hint — ``True``
    when the DB returned a full batch (caller should keep paging).
    """
    stmt = (
        select(TerminalOrder)
        .join(Terminal, TerminalOrder.terminal_id == Terminal.id)
        .where(
            Terminal.box_id == box.id,
            TerminalOrder.id > since,
        )
        .order_by(TerminalOrder.id.asc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    orders = list(result.scalars().all())

    return {
        "trades": [_trade_dict(o) for o in orders],
        "next_cursor": orders[-1].id if orders else since,
        "has_more": len(orders) == limit,
    }


# ---------------------------------------------------------------------------
# Admin: master-side orders
# (Must be declared BEFORE ``/terminal/{id}`` so ``/master`` wins the
# literal match. ``/terminal/...`` uses a different path segment so the
# ordering actually doesn't matter here, but keep it explicit.)
# ---------------------------------------------------------------------------


@router.get("/master")
async def master_trades(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    master_id: int | None = Query(None),
    coin: str | None = Query(None),
) -> dict[str, Any]:
    conditions = []
    if master_id is not None:
        conditions.append(MasterOrder.master_id == master_id)
    if coin is not None:
        conditions.append(MasterOrder.coin == coin)

    total = await db.scalar(
        select(func.count()).select_from(MasterOrder).where(*conditions)
    )

    stmt = (
        select(MasterOrder)
        .where(*conditions)
        .order_by(MasterOrder.created_at.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    result = await db.execute(stmt)
    orders = list(result.scalars().all())

    return {
        "page": page,
        "per_page": per_page,
        "total": int(total or 0),
        "items": [_master_trade_dict(o) for o in orders],
    }


# ---------------------------------------------------------------------------
# Box: per-terminal history
# ---------------------------------------------------------------------------


@router.get("/terminal/{terminal_id}")
async def terminal_trades(
    terminal_id: int,
    box: Box = Depends(get_current_box),
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
) -> dict[str, Any]:
    terminal = await db.get(Terminal, terminal_id)
    if terminal is None or terminal.box_id != box.id:
        raise HTTPException(status_code=404, detail="Terminal not found")

    total = await db.scalar(
        select(func.count())
        .select_from(TerminalOrder)
        .where(TerminalOrder.terminal_id == terminal_id)
    )

    stmt = (
        select(TerminalOrder)
        .where(TerminalOrder.terminal_id == terminal_id)
        .order_by(TerminalOrder.created_at.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    result = await db.execute(stmt)
    orders = list(result.scalars().all())

    items = [_trade_dict(o) for o in orders]
    await _enrich_cancel_items(items, db)

    return {
        "page": page,
        "per_page": per_page,
        "total": int(total or 0),
        "items": items,
    }


# ---------------------------------------------------------------------------
# Admin: filterable terminal trade list
# ---------------------------------------------------------------------------


@router.get("")
async def list_trades(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    status: str | None = Query(None),
    coin: str | None = Query(None),
    terminal_id: int | None = Query(None),
    master_id: int | None = Query(None),
) -> dict[str, Any]:
    conditions = []
    if status is not None:
        conditions.append(TerminalOrder.status == status)
    if coin is not None:
        conditions.append(TerminalOrder.coin == coin)
    if terminal_id is not None:
        conditions.append(TerminalOrder.terminal_id == terminal_id)

    base = (
        select(TerminalOrder, MasterOrder.order_type.label("mo_type"))
        .outerjoin(MasterOrder, TerminalOrder.master_order_id == MasterOrder.id)
    )
    count_base = (
        select(func.count())
        .select_from(TerminalOrder)
        .outerjoin(MasterOrder, TerminalOrder.master_order_id == MasterOrder.id)
    )
    if master_id is not None:
        conditions.append(MasterOrder.master_id == master_id)

    total = await db.scalar(count_base.where(*conditions))

    stmt = (
        base.where(*conditions)
        .order_by(TerminalOrder.created_at.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    result = await db.execute(stmt)
    items = []
    for row in result.all():
        d = _trade_dict(row[0])
        d["order_type"] = row[1]
        items.append(d)

    await _enrich_cancel_items(items, db)

    return {
        "page": page,
        "per_page": per_page,
        "total": int(total or 0),
        "items": items,
    }


# ---------------------------------------------------------------------------
# Aggregate endpoints (admin + trader)
# ---------------------------------------------------------------------------


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


async def _trader_master_id(user: User, db: AsyncSession) -> int | None:
    """Return the active master id linked to ``user`` (trader only)."""
    if user.role != "trader":
        return None
    result = await db.execute(
        select(Master.id).where(
            Master.user_id == user.id,
            Master.status == "active",
        )
    )
    return result.scalar_one_or_none()


@router.get("/master/{order_id}/copies")
async def get_order_copies(
    order_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Aggregate copy stats for a single ``master_order``."""
    order = await db.get(MasterOrder, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Master order not found")

    if user.role == "trader":
        trader_master = await _trader_master_id(user, db)
        if trader_master is None or trader_master != order.master_id:
            raise HTTPException(status_code=403, detail="Not your master")

    agg_stmt = select(
        func.count(TerminalOrder.id).label("total"),
        func.count(TerminalOrder.id)
        .filter(TerminalOrder.status == "filled")
        .label("filled"),
        func.count(TerminalOrder.id)
        .filter(TerminalOrder.status == "failed")
        .label("failed"),
        func.count(TerminalOrder.id)
        .filter(TerminalOrder.status == "skipped")
        .label("skipped"),
        func.coalesce(func.sum(TerminalOrder.filled_size), 0).label("total_volume"),
        func.avg(TerminalOrder.price)
        .filter(TerminalOrder.status == "filled")
        .label("avg_price"),
        func.min(TerminalOrder.price)
        .filter(TerminalOrder.status == "filled")
        .label("min_price"),
        func.max(TerminalOrder.price)
        .filter(TerminalOrder.status == "filled")
        .label("max_price"),
        func.avg(TerminalOrder.slippage_bps)
        .filter(TerminalOrder.status == "filled")
        .label("avg_slippage"),
        func.max(TerminalOrder.slippage_bps)
        .filter(TerminalOrder.status == "filled")
        .label("max_slippage"),
        func.avg(TerminalOrder.latency_ms)
        .filter(TerminalOrder.status == "filled")
        .label("avg_latency"),
        func.min(TerminalOrder.latency_ms)
        .filter(TerminalOrder.status == "filled")
        .label("min_latency"),
        func.max(TerminalOrder.latency_ms)
        .filter(TerminalOrder.status == "filled")
        .label("max_latency"),
        func.coalesce(func.sum(TerminalOrder.closed_pnl), 0).label("total_pnl"),
        func.coalesce(func.sum(TerminalOrder.fee), 0).label("total_fees"),
    ).where(TerminalOrder.master_order_id == order_id)
    agg = (await db.execute(agg_stmt)).one()

    total = int(agg.total or 0)
    filled = int(agg.filled or 0)
    success_rate = round(filled / total * 100, 1) if total > 0 else 0.0

    # best / worst depend on side: buy → lower price is better, sell → higher is better.
    if order.side == "B":
        best_price = _float_or_none(agg.min_price)
        worst_price = _float_or_none(agg.max_price)
    else:
        best_price = _float_or_none(agg.max_price)
        worst_price = _float_or_none(agg.min_price)

    return {
        "master_order_id": order_id,
        "master_order": {
            "coin": order.coin,
            "side": order.side,
            "direction": order.direction,
            "size": str(order.size),
            "price": str(order.price),
            "leverage": order.leverage,
            "hl_time": order.hl_time,
            "position_group": order.position_group,
        },
        "copies": {
            "total": total,
            "filled": filled,
            "failed": int(agg.failed or 0),
            "skipped": int(agg.skipped or 0),
            "success_rate": success_rate,
        },
        "price": {
            "master": str(order.price),
            "avg": _float_or_none(agg.avg_price),
            "best": best_price,
            "worst": worst_price,
        },
        "slippage_bps": {
            "avg": _float_or_none(agg.avg_slippage),
            "max": _float_or_none(agg.max_slippage),
        },
        "latency_ms": {
            "avg": _int_or_none(agg.avg_latency),
            "min": _int_or_none(agg.min_latency),
            "max": _int_or_none(agg.max_latency),
        },
        "volume": _float_or_none(agg.total_volume),
        "total_pnl": _float_or_none(agg.total_pnl),
        "total_fees": _float_or_none(agg.total_fees),
    }


@router.get("/feed")
async def get_trades_feed(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(20, ge=1, le=100),
    page: int = Query(1, ge=1),
    master_id: int | None = Query(None),
    coin: str | None = Query(None),
) -> dict[str, Any]:
    """Recent master_orders with inline per-order copy stats.

    * Trader → always scoped to their own master.
    * Admin → optional ``master_id`` filter.
    """
    conditions: list[Any] = []
    if user.role == "trader":
        trader_master = await _trader_master_id(user, db)
        if trader_master is None:
            return {"items": [], "total": 0, "page": page, "per_page": limit}
        conditions.append(MasterOrder.master_id == trader_master)
    elif master_id is not None:
        conditions.append(MasterOrder.master_id == master_id)

    if coin is not None:
        conditions.append(MasterOrder.coin == coin)

    stmt = (
        select(
            MasterOrder.id.label("mo_id"),
            MasterOrder.master_id,
            MasterOrder.coin,
            MasterOrder.side,
            MasterOrder.direction,
            MasterOrder.size,
            MasterOrder.price,
            MasterOrder.leverage,
            MasterOrder.position_group,
            MasterOrder.hl_time,
            MasterOrder.created_at,
            MasterOrder.order_type,
            MasterOrder.closed_pnl.label("master_closed_pnl"),
            MasterOrder.fee.label("master_fee_val"),
            func.count(TerminalOrder.id).label("copies_total"),
            func.count(TerminalOrder.id)
            .filter(TerminalOrder.status.in_(["placed", "filled", "expired", "canceled"]))
            .label("copies_sent"),
            func.count(TerminalOrder.id)
            .filter(TerminalOrder.status == "filled")
            .label("copies_filled"),
            func.count(TerminalOrder.id)
            .filter(TerminalOrder.status == "placed")
            .label("copies_placed"),
            func.count(TerminalOrder.id)
            .filter(TerminalOrder.status == "failed")
            .label("copies_failed"),
            func.avg(TerminalOrder.slippage_bps)
            .filter(TerminalOrder.status == "filled")
            .label("avg_slippage"),
            func.avg(TerminalOrder.latency_ms)
            .filter(TerminalOrder.status == "filled")
            .label("avg_latency"),
            func.max(TerminalOrder.latency_ms)
            .filter(TerminalOrder.status == "filled")
            .label("max_latency"),
            func.coalesce(func.sum(TerminalOrder.closed_pnl), 0).label("total_pnl"),
            func.coalesce(func.sum(TerminalOrder.fee), 0).label("total_fees"),
        )
        .outerjoin(
            TerminalOrder, TerminalOrder.master_order_id == MasterOrder.id
        )
        .where(*conditions)
        .group_by(MasterOrder.id, MasterOrder.order_type)
        .order_by(MasterOrder.created_at.desc())
        .offset((page - 1) * limit)
        .limit(limit)
    )
    total = await db.scalar(
        select(func.count()).select_from(MasterOrder).where(*conditions)
    )
    rows = (await db.execute(stmt)).all()

    items: list[dict[str, Any]] = []
    for row in rows:
        copies_total = int(row.copies_total or 0)
        copies_sent = int(row.copies_sent or 0)
        copies_filled = int(row.copies_filled or 0)
        copies_placed = int(row.copies_placed or 0)
        copies_failed = int(row.copies_failed or 0)
        copies_successful = copies_total - copies_failed
        success_rate = (
            round(copies_successful / copies_total * 100, 1) if copies_total else 0.0
        )
        items.append(
            {
                "id": row.mo_id,
                "master_id": row.master_id,
                "coin": row.coin,
                "side": row.side,
                "direction": row.direction,
                "size": str(row.size),
                "price": str(row.price),
                "leverage": row.leverage,
                "position_group": row.position_group,
                "hl_time": row.hl_time,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "copies": {
                    "total": copies_total,
                    "sent": copies_sent,
                    "filled": copies_filled,
                    "placed": copies_placed,
                    "failed": int(row.copies_failed or 0),
                    "success": copies_successful,
                    "success_rate": success_rate,
                },
                "order_type": row.order_type,
                "avg_slippage_bps": _float_or_none(row.avg_slippage),
                "avg_latency_ms": _int_or_none(row.avg_latency),
                "max_latency_ms": _int_or_none(row.max_latency),
                "total_pnl": _float_or_none(row.total_pnl),
                "total_fees": _float_or_none(row.total_fees),
                "master_pnl": _float_or_none(row.master_closed_pnl),
                "master_fee": _float_or_none(row.master_fee_val),
            }
        )
    return {"items": items, "total": int(total or 0), "page": page, "per_page": limit}


@router.get("/positions")
async def get_positions_grouped(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    master_id: int | None = Query(None),
    status: str = Query("open", pattern="^(open|closed|all)$"),
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    """Fill-level view of logical positions, grouped by ``position_group``."""
    conditions: list[Any] = [MasterOrder.position_group.is_not(None)]

    if user.role == "trader":
        trader_master = await _trader_master_id(user, db)
        if trader_master is None:
            return {"items": []}
        conditions.append(MasterOrder.master_id == trader_master)
    elif master_id is not None:
        conditions.append(MasterOrder.master_id == master_id)

    stmt = (
        select(
            MasterOrder.id.label("mo_id"),
            MasterOrder.master_id,
            MasterOrder.coin,
            MasterOrder.direction,
            MasterOrder.size,
            MasterOrder.price,
            MasterOrder.position_group,
            MasterOrder.hl_time,
            MasterOrder.closed_pnl,
            func.count(TerminalOrder.id).label("copies_total"),
            func.count(TerminalOrder.id)
            .filter(TerminalOrder.status == "filled")
            .label("copies_filled"),
            func.count(TerminalOrder.id)
            .filter(TerminalOrder.status == "failed")
            .label("copies_failed"),
            func.coalesce(func.sum(TerminalOrder.closed_pnl), 0).label(
                "copies_pnl_sum"
            ),
        )
        .outerjoin(
            TerminalOrder, TerminalOrder.master_order_id == MasterOrder.id
        )
        .where(*conditions)
        .group_by(MasterOrder.id)
        .order_by(MasterOrder.hl_time)
    )
    rows = (await db.execute(stmt)).all()

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row.position_group, []).append(
            {
                "id": row.mo_id,
                "coin": row.coin,
                "direction": row.direction,
                "size": row.size,
                "price": row.price,
                "hl_time": row.hl_time,
                "closed_pnl": row.closed_pnl,
                "copies_total": int(row.copies_total or 0),
                "copies_filled": int(row.copies_filled or 0),
                "copies_failed": int(row.copies_failed or 0),
                "copies_pnl_sum": row.copies_pnl_sum,
            }
        )

    items: list[dict[str, Any]] = []
    for pg, fills in grouped.items():
        opens = [f for f in fills if f["direction"].startswith("Open")]
        closes = [f for f in fills if f["direction"].startswith("Close")]
        open_sum = sum((f["size"] for f in opens), Decimal("0"))
        close_sum = sum((f["size"] for f in closes), Decimal("0"))
        remaining = open_sum - close_sum
        position_status = "open" if remaining > 0 else "closed"

        if status == "open" and position_status != "open":
            continue
        if status == "closed" and position_status != "closed":
            continue

        first_open = opens[0] if opens else fills[0]
        side = "long" if "Long" in first_open["direction"] else "short"

        if open_sum > 0:
            weighted_num = sum(
                (f["price"] * f["size"] for f in opens), Decimal("0")
            )
            avg_entry = str(weighted_num / open_sum)
        else:
            avg_entry = None

        realized_pnl = sum((f["closed_pnl"] for f in fills), Decimal("0"))
        total_copies_pnl = sum(
            (Decimal(str(f["copies_pnl_sum"] or 0)) for f in fills),
            Decimal("0"),
        )

        latest_hl_time = max(f["hl_time"] for f in fills)

        items.append(
            {
                "position_group": pg,
                "coin": first_open["coin"],
                "side": side,
                "status": position_status,
                "total_size": str(remaining),
                "avg_entry": avg_entry,
                "fills": [
                    {
                        "id": f["id"],
                        "direction": f["direction"],
                        "size": str(f["size"]),
                        "price": str(f["price"]),
                        "hl_time": f["hl_time"],
                        "copies": {
                            "total": f["copies_total"],
                            "filled": f["copies_filled"],
                            "failed": f["copies_failed"],
                        },
                    }
                    for f in fills
                ],
                "realized_pnl": str(realized_pnl),
                "total_copies_pnl": str(total_copies_pnl),
                "_latest_hl_time": latest_hl_time,
            }
        )

    items.sort(key=lambda x: x["_latest_hl_time"], reverse=True)
    for item in items:
        del item["_latest_hl_time"]
    return {"items": items[:limit]}
