"""``/api/v1/boxes/*`` — admin CRUD for B2B boxes."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import orjson
import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import deps as api_deps
from src.api.deps import get_db, get_redis, require_admin
from src.common.models import Box, BoxMaster, Master, Terminal, TerminalDesync, User

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/v1/boxes", tags=["boxes"])


class CreateBoxRequest(BaseModel):
    name: str
    url: str | None = None
    slots: int = 100


class UpdateBoxRequest(BaseModel):
    name: str | None = None
    url: str | None = None
    slots: int | None = None
    status: str | None = None


SUPPORTED_PLATFORMS = {"hyperliquid", "asterdex"}


class AdminCreateTerminalRequest(BaseModel):
    box_id: int
    master_id: int
    wallet_address: str
    agent_address: str
    agent_key: str
    amount: float
    subscription_days: int = Field(default=365, ge=1)
    platform: str = Field(default="hyperliquid")


FOLLOWERS_PREFIX = "followers:master:"


async def _fetch_and_store_balance(terminal_id: int, master_id: int, wallet_address: str) -> None:
    """Fetch balance from HL immediately after terminal creation and persist it."""
    hl = api_deps._hl_client
    redis = api_deps._redis_client
    factory = api_deps._session_factory
    if hl is None or factory is None:
        return
    try:
        state = await hl.get_clearinghouse_state(wallet_address)
        margin = state.get("marginSummary", {}) or {}
        account_value = margin.get("accountValue", "0")

        if float(account_value) == 0:
            try:
                spot = await hl._post_info({"type": "spotClearinghouseState", "user": wallet_address})
                usdc = next((b for b in spot.get("balances", []) if b["coin"] == "USDC"), None)
                if usdc:
                    account_value = usdc["total"]
            except Exception:
                pass

        now = datetime.now(timezone.utc)
        async with factory() as session:
            await session.execute(
                update(Terminal)
                .where(Terminal.id == terminal_id)
                .values(
                    balance=Decimal(account_value),
                    margin_used=Decimal(str(margin.get("totalMarginUsed", "0"))),
                    last_balance_update=now,
                )
            )
            await session.commit()

        position_sizes = {
            pos["position"]["coin"]: str(pos["position"].get("szi", "0"))
            for pos in (state.get("assetPositions") or [])
            if pos.get("position", {}).get("coin")
        }

        if redis is not None:
            key = f"{FOLLOWERS_PREFIX}{master_id}"
            raw = await redis.hget(key, str(terminal_id))
            if raw is not None:
                try:
                    current = orjson.loads(raw)
                    current["balance"] = account_value
                    current["margin_used"] = str(margin.get("totalMarginUsed", "0"))
                    current["position_sizes"] = position_sizes
                    await redis.hset(key, str(terminal_id), orjson.dumps(current))
                except Exception:
                    pass

        log.info("immediate_balance_fetched", terminal_id=terminal_id, balance=account_value)
    except Exception as exc:
        log.error("immediate_balance_fetch_error", terminal_id=terminal_id, error=str(exc))


def _box_dict(b: Box) -> dict[str, Any]:
    return {
        "id": b.id,
        "name": b.name,
        "url": b.url,
        "token": b.token,
        "status": b.status,
        "slots": b.slots,
    }


@router.get("")
async def list_boxes(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
) -> dict[str, Any]:
    total = await db.scalar(select(func.count()).select_from(Box))
    stmt = (
        select(Box)
        .order_by(Box.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    rows = (await db.execute(stmt)).scalars().all()
    return {
        "page": page,
        "per_page": per_page,
        "total": int(total or 0),
        "items": [_box_dict(b) for b in rows],
    }


@router.post("")
async def create_box(
    body: CreateBoxRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    box = Box(
        name=body.name,
        url=body.url,
        token=secrets.token_urlsafe(32),
        slots=body.slots,
    )
    db.add(box)
    await db.flush()
    await db.refresh(box)
    return _box_dict(box)


@router.get("/{box_id}")
async def get_box(
    box_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    box = await db.get(Box, box_id)
    if box is None:
        raise HTTPException(status_code=404, detail="Box not found")
    return _box_dict(box)


@router.patch("/{box_id}")
async def update_box(
    box_id: int,
    body: UpdateBoxRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    box = await db.get(Box, box_id)
    if box is None:
        raise HTTPException(status_code=404, detail="Box not found")
    updates = body.model_dump(exclude_unset=True)
    if "name" in updates and updates["name"] is not None:
        box.name = updates["name"]
    if "url" in updates:
        box.url = updates["url"]
    if "slots" in updates and updates["slots"] is not None:
        box.slots = updates["slots"]
    if "status" in updates and updates["status"] is not None:
        box.status = updates["status"]
    await db.flush()
    await db.refresh(box)
    return _box_dict(box)


@router.post("/{box_id}/regenerate-token")
async def regenerate_token(
    box_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    box = await db.get(Box, box_id)
    if box is None:
        raise HTTPException(status_code=404, detail="Box not found")
    box.token = secrets.token_urlsafe(32)
    await db.flush()
    return {"token": box.token}


@router.get("/{box_id}/masters")
async def list_box_masters(
    box_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    """Masters assigned to this box via box_masters."""
    stmt = (
        select(Master, BoxMaster.status.label("link_status"))
        .join(BoxMaster, BoxMaster.master_id == Master.id)
        .where(BoxMaster.box_id == box_id)
        .order_by(Master.id)
    )
    rows = (await db.execute(stmt)).all()
    return [
        {
            "id": r.Master.id,
            "name": r.Master.name,
            "status": r.Master.status,
            "link_status": r.link_status,
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Admin terminal listing (lives here to avoid circular import with the
# box-auth terminals router)
# ---------------------------------------------------------------------------


@router.post("/admin/terminals")
async def admin_create_terminal(
    body: AdminCreateTerminalRequest,
    background_tasks: BackgroundTasks,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Admin creates a terminal on behalf of any box."""
    from src.api.routes.terminals import _encryption_key
    from src.common.crypto import encrypt_key

    if body.platform not in SUPPORTED_PLATFORMS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown platform '{body.platform}'. Supported: {sorted(SUPPORTED_PLATFORMS)}",
        )

    box = await db.get(Box, body.box_id)
    if box is None:
        raise HTTPException(status_code=404, detail="Box not found")
    if box.slots <= 0:
        raise HTTPException(status_code=400, detail="No available slots")

    bm_row = await db.execute(
        select(BoxMaster).where(
            BoxMaster.box_id == body.box_id,
            BoxMaster.master_id == body.master_id,
            BoxMaster.status == "active",
        )
    )
    if bm_row.scalar_one_or_none() is None:
        raise HTTPException(status_code=403, detail="Master not available for this box")

    master = await db.get(Master, body.master_id)
    if master is None or master.status != "active":
        raise HTTPException(status_code=400, detail="Master not active")

    amount_dec = Decimal(str(body.amount))
    if amount_dec < master.deposit:
        raise HTTPException(
            status_code=400,
            detail=f"Amount below minimum deposit ({master.deposit})",
        )

    encrypted = encrypt_key(body.agent_key, _encryption_key())
    ratio = int(amount_dec / master.deposit)
    now = datetime.now(timezone.utc)

    terminal = Terminal(
        box_id=body.box_id,
        master_id=body.master_id,
        wallet_address=body.wallet_address,
        agent_address=body.agent_address,
        agent_key_encrypted=encrypted,
        agent_key_expires_at=now + timedelta(days=180),
        subscription_expires_at=now + timedelta(days=body.subscription_days),
        amount=amount_dec,
        ratio=ratio,
        platform=body.platform,
    )
    db.add(terminal)
    box.slots -= 1

    await db.flush()
    await db.refresh(terminal)

    background_tasks.add_task(
        _fetch_and_store_balance, terminal.id, terminal.master_id, terminal.wallet_address
    )
    log.info("admin_terminal_created", box_id=body.box_id, terminal_id=terminal.id, master_id=body.master_id)
    return {
        "id": terminal.id,
        "box_id": terminal.box_id,
        "master_id": terminal.master_id,
        "wallet_address": terminal.wallet_address,
        "status": terminal.status,
        "amount": str(terminal.amount),
        "ratio": terminal.ratio,
        "platform": terminal.platform,
    }


class AdminSetTerminalStatusRequest(BaseModel):
    status: str  # "active" | "disabled"


@router.patch("/admin/terminals/{terminal_id}/status")
async def admin_set_terminal_status(
    terminal_id: int,
    body: AdminSetTerminalStatusRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if body.status not in ("active", "disabled"):
        raise HTTPException(status_code=400, detail="Status must be 'active' or 'disabled'")

    terminal = await db.get(Terminal, terminal_id)
    if terminal is None:
        raise HTTPException(status_code=404, detail="Terminal not found")

    if terminal.status != body.status:
        box = await db.get(Box, terminal.box_id)
        if body.status == "active" and terminal.status == "disabled":
            if box is not None:
                if box.slots <= 0:
                    raise HTTPException(status_code=400, detail="No available slots")
                box.slots -= 1
        elif body.status == "disabled" and terminal.status != "disabled":
            if box is not None:
                box.slots += 1
        terminal.status = body.status
        await db.flush()
        log.info("admin_terminal_status_changed", terminal_id=terminal_id, new_status=body.status)

    return {"status": "ok", "terminal_id": terminal_id, "new_status": terminal.status}


@router.post("/admin/terminals/{terminal_id}/reset-errors")
async def admin_reset_terminal_errors(
    terminal_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    terminal = await db.get(Terminal, terminal_id)
    if terminal is None:
        raise HTTPException(status_code=404, detail="Terminal not found")

    terminal.error_count = 0
    terminal.last_error = None
    terminal.last_error_at = None
    if terminal.status == "error":
        terminal.status = "active"
    await db.flush()
    log.info("admin_terminal_errors_reset", terminal_id=terminal_id)
    return {"status": "ok", "terminal_id": terminal_id}


@router.get("/admin/monitor")
async def admin_monitor(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> dict[str, Any]:
    """Monitor view: terminals with errors + active desyncs + recent blocked commands."""
    error_stmt = (
        select(Terminal, Box, Master)
        .join(Box, Box.id == Terminal.box_id)
        .join(Master, Master.id == Terminal.master_id)
        .where(or_(Terminal.status == "error", Terminal.error_count > 0))
        .order_by(Terminal.error_count.desc(), Terminal.id.desc())
    )
    error_rows = (await db.execute(error_stmt)).all()

    desync_stmt = (
        select(TerminalDesync, Terminal, Box)
        .join(Terminal, Terminal.id == TerminalDesync.terminal_id)
        .join(Box, Box.id == Terminal.box_id)
        .where(TerminalDesync.resolved_at.is_(None))
        .order_by(TerminalDesync.detected_at.desc())
        .limit(500)
    )
    desync_rows = (await db.execute(desync_stmt)).all()

    # Read last 100 blocked commands from Redis and enrich with DB info
    blocked_commands: list[dict[str, Any]] = []
    raw_blocked = await redis.lrange("blocked_commands_log", 0, 99)
    if raw_blocked:
        raw_entries: list[dict[str, Any]] = []
        terminal_ids_needed: set[int] = set()
        master_ids_needed: set[int] = set()
        for raw in raw_blocked:
            try:
                entry = orjson.loads(raw)
                raw_entries.append(entry)
                for tid in entry.get("blocked_terminal_ids", []):
                    terminal_ids_needed.add(int(tid))
                master_ids_needed.add(int(entry["master_id"]))
            except Exception:
                continue

        terminal_info: dict[int, dict[str, Any]] = {}
        if terminal_ids_needed:
            t_stmt = (
                select(Terminal, Box)
                .join(Box, Box.id == Terminal.box_id)
                .where(Terminal.id.in_(terminal_ids_needed))
            )
            for r in (await db.execute(t_stmt)).all():
                terminal_info[r.Terminal.id] = {
                    "box_id": r.Box.id,
                    "box_name": r.Box.name,
                    "wallet_address": r.Terminal.wallet_address,
                }

        master_info: dict[int, str] = {}
        if master_ids_needed:
            for m in (await db.execute(select(Master).where(Master.id.in_(master_ids_needed)))).scalars().all():
                master_info[m.id] = m.name

        # Check which entries still have an active desync in Redis.
        # Reconciliation deletes desync:{tid}:{mid} on auto-resolve, so a
        # missing key means the desync (and the trade) is already gone.
        desync_key_values: dict[str, bytes | None] = {}
        desync_keys_needed: set[str] = set()
        for entry in raw_entries:
            mid_str = str(int(entry["master_id"]))
            for tid in entry.get("blocked_terminal_ids", []):
                desync_keys_needed.add(f"desync:{int(tid)}:{mid_str}")
        if desync_keys_needed:
            desync_keys_list = list(desync_keys_needed)
            pipe = redis.pipeline()
            for k in desync_keys_list:
                pipe.get(k)
            desync_key_values = dict(zip(desync_keys_list, await pipe.execute()))

        def _entry_still_active(entry: dict[str, Any]) -> bool:
            mid = int(entry["master_id"])
            coin = entry.get("coin", "")
            side = entry.get("position_side", "")
            for tid in entry.get("blocked_terminal_ids", []):
                raw_val = desync_key_values.get(f"desync:{int(tid)}:{mid}")
                if not raw_val:
                    continue
                try:
                    if any(
                        d.get("coin") == coin and d.get("side") == side
                        for d in orjson.loads(raw_val)
                    ):
                        return True
                except Exception:
                    return True
            return False

        for entry in raw_entries:
            if not _entry_still_active(entry):
                continue
            terminals = []
            for tid in entry.get("blocked_terminal_ids", []):
                tid_int = int(tid)
                info = terminal_info.get(tid_int, {})
                terminals.append({
                    "terminal_id": tid_int,
                    "box_id": info.get("box_id"),
                    "box_name": info.get("box_name", "—"),
                    "wallet_address": info.get("wallet_address", ""),
                })
            master_id = int(entry["master_id"])
            blocked_commands.append({
                "master_id": master_id,
                "master_name": master_info.get(master_id, "—"),
                "coin": entry.get("coin", ""),
                "position_side": entry.get("position_side", ""),
                "command_type": entry.get("command_type", "fill"),
                "blocked_terminals": terminals,
                "blocked_at": entry.get("blocked_at", ""),
            })

    return {
        "errors": [
            {
                "terminal_id": r.Terminal.id,
                "box_id": r.Box.id,
                "box_name": r.Box.name,
                "master_id": r.Terminal.master_id,
                "master_name": r.Master.name,
                "wallet_address": r.Terminal.wallet_address,
                "platform": r.Terminal.platform,
                "status": r.Terminal.status,
                "error_count": r.Terminal.error_count,
                "last_error": r.Terminal.last_error,
                "last_error_at": r.Terminal.last_error_at.isoformat() if r.Terminal.last_error_at else None,
            }
            for r in error_rows
        ],
        "desyncs": [
            {
                "id": r.TerminalDesync.id,
                "terminal_id": r.Terminal.id,
                "box_id": r.Box.id,
                "box_name": r.Box.name,
                "master_id": r.TerminalDesync.master_id,
                "wallet_address": r.Terminal.wallet_address,
                "platform": r.Terminal.platform,
                "desync_type": r.TerminalDesync.desync_type,
                "coin": r.TerminalDesync.coin,
                "position_side": r.TerminalDesync.position_side,
                "detail": r.TerminalDesync.detail,
                "detected_at": r.TerminalDesync.detected_at.isoformat() if r.TerminalDesync.detected_at else None,
            }
            for r in desync_rows
        ],
        "blocked_commands": blocked_commands,
    }


@router.delete("/admin/terminals/{terminal_id}")
async def admin_delete_terminal(
    terminal_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    terminal = await db.get(Terminal, terminal_id)
    if terminal is None:
        raise HTTPException(status_code=404, detail="Terminal not found")
    box = await db.get(Box, terminal.box_id)
    if box is not None and terminal.status != "disabled":
        box.slots += 1
    await db.delete(terminal)
    await db.flush()
    log.info("admin_terminal_deleted", terminal_id=terminal_id)
    return {"status": "ok", "terminal_id": terminal_id}


@router.get("/admin/terminals")
async def list_all_terminals(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    status: str | None = Query(None),
    master_id: int | None = Query(None),
    box_id: int | None = Query(None),
) -> dict[str, Any]:
    """Admin view of all terminals across every box."""
    conditions: list[Any] = []
    if status:
        conditions.append(Terminal.status == status)
    if master_id:
        conditions.append(Terminal.master_id == master_id)
    if box_id:
        conditions.append(Terminal.box_id == box_id)

    total = await db.scalar(
        select(func.count()).select_from(Terminal).where(*conditions)
    )
    stmt = (
        select(Terminal)
        .where(*conditions)
        .order_by(Terminal.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return {
        "page": page,
        "per_page": per_page,
        "total": int(total or 0),
        "items": [
            {
                "id": t.id,
                "box_id": t.box_id,
                "master_id": t.master_id,
                "wallet_address": t.wallet_address,
                "agent_address": t.agent_address,
                "status": t.status,
                "amount": str(t.amount),
                "ratio": t.ratio,
                "balance": str(t.balance),
                "margin_used": str(t.margin_used),
                "error_count": t.error_count,
                "last_error": t.last_error,
                "last_error_at": t.last_error_at.isoformat() if t.last_error_at else None,
                "agent_key_expires_at": t.agent_key_expires_at.isoformat() if t.agent_key_expires_at else None,
                "subscription_expires_at": t.subscription_expires_at.isoformat() if t.subscription_expires_at else None,
                "last_balance_update": t.last_balance_update.isoformat() if t.last_balance_update else None,
                "created_at": t.created_at.isoformat() if t.created_at else None,
                "platform": t.platform,
            }
            for t in rows
        ],
    }
