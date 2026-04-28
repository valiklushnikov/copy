"""``/api/v1/terminals/*`` routes — box-facing terminal management.

Every endpoint here authenticates the caller as a :class:`Box` via the
``Authorization: Bearer <box.token>`` header, operates only on
terminals owned by that box, and enforces the ``BoxMaster`` access list
when activating new terminals.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_current_box, get_db
from src.common.crypto import encrypt_key
from src.common.models import Box, BoxMaster, Master, Terminal
from src.common.schemas import PaginatedResponse, TerminalResponse

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/v1/terminals", tags=["terminals"])

KEY_TTL_DAYS = 180  # fresh-key lifetime on activate and rotate


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class ActivateRequest(BaseModel):
    master_id: int
    wallet_address: str
    agent_address: str
    agent_key: str  # plaintext — encrypted before storage
    amount: float
    subscription_days: int = Field(default=365, ge=1)


class RotateKeyRequest(BaseModel):
    agent_address: str
    agent_key: str  # plaintext — encrypted before storage


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _encryption_key() -> str:
    """Resolve the coordinator encryption key from the deps-held settings."""
    # Imported lazily to avoid a circular import (deps imports models,
    # models are imported here too).
    from src.api import deps as api_deps

    settings = api_deps._settings
    key = getattr(settings, "encryption_key", None)
    if not key:
        raise HTTPException(
            status_code=500, detail="encryption_key not configured"
        )
    return key


def _to_response(t: Terminal) -> TerminalResponse:
    """Manually build a :class:`TerminalResponse` — Pydantic v2 does not
    auto-coerce ``Decimal`` → ``str``, so we do it explicitly here."""
    return TerminalResponse(
        id=t.id,
        box_id=t.box_id,
        master_id=t.master_id,
        wallet_address=t.wallet_address,
        agent_address=t.agent_address,
        status=t.status,
        amount=str(t.amount),
        ratio=t.ratio,
        balance=str(t.balance),
        margin_used=str(t.margin_used),
        error_count=t.error_count,
        last_error=t.last_error,
        last_balance_update=t.last_balance_update,
        created_at=t.created_at,
    )


async def _load_owned_terminal(
    db: AsyncSession, box: Box, terminal_id: int
) -> Terminal:
    """Fetch a terminal and ensure it belongs to ``box`` — 404 otherwise."""
    terminal = await db.get(Terminal, terminal_id)
    if terminal is None or terminal.box_id != box.id:
        raise HTTPException(status_code=404, detail="Terminal not found")
    return terminal


# ---------------------------------------------------------------------------
# Activate / deactivate / rotate
# ---------------------------------------------------------------------------


@router.post("/activate", response_model=TerminalResponse)
async def activate_terminal(
    body: ActivateRequest,
    box: Box = Depends(get_current_box),
    db: AsyncSession = Depends(get_db),
) -> TerminalResponse:
    if box.slots <= 0:
        raise HTTPException(status_code=400, detail="No available slots")

    # Access-control: the box must have an active subscription to this master.
    bm_row = await db.execute(
        select(BoxMaster).where(
            BoxMaster.box_id == box.id,
            BoxMaster.master_id == body.master_id,
            BoxMaster.status == "active",
        )
    )
    if bm_row.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=403, detail="Master not available for this box"
        )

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
    ratio = int(amount_dec / master.deposit)  # floor division for positives
    now = datetime.now(timezone.utc)

    terminal = Terminal(
        box_id=box.id,
        master_id=body.master_id,
        wallet_address=body.wallet_address,
        agent_address=body.agent_address,
        agent_key_encrypted=encrypted,
        agent_key_expires_at=now + timedelta(days=KEY_TTL_DAYS),
        subscription_expires_at=now + timedelta(days=body.subscription_days),
        amount=amount_dec,
        ratio=ratio,
    )
    db.add(terminal)
    box.slots -= 1

    await db.flush()
    await db.refresh(terminal)

    log.info(
        "terminal_activated",
        box_id=box.id,
        terminal_id=terminal.id,
        master_id=body.master_id,
    )
    return _to_response(terminal)


@router.post("/{terminal_id}/deactivate")
async def deactivate_terminal(
    terminal_id: int,
    box: Box = Depends(get_current_box),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    terminal = await _load_owned_terminal(db, box, terminal_id)

    if terminal.status != "disabled":
        terminal.status = "disabled"
        box.slots += 1  # return the slot to the pool
        log.info(
            "terminal_deactivated",
            box_id=box.id,
            terminal_id=terminal_id,
        )

    return {"status": "ok", "terminal_id": terminal_id}


@router.patch("/{terminal_id}/rotate-key")
async def rotate_key(
    terminal_id: int,
    body: RotateKeyRequest,
    box: Box = Depends(get_current_box),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    terminal = await _load_owned_terminal(db, box, terminal_id)

    encrypted = encrypt_key(body.agent_key, _encryption_key())
    new_expires = datetime.now(timezone.utc) + timedelta(days=KEY_TTL_DAYS)

    terminal.agent_address = body.agent_address
    terminal.agent_key_encrypted = encrypted
    terminal.agent_key_expires_at = new_expires

    # Rotating the key can also be the recovery path for an error-state
    # terminal — clear the error counter.
    if terminal.status == "error":
        terminal.status = "active"
        terminal.error_count = 0
        terminal.last_error = None
        terminal.last_error_at = None

    log.info(
        "terminal_key_rotated",
        box_id=box.id,
        terminal_id=terminal_id,
    )
    return {"status": "ok", "expires_at": new_expires.isoformat()}


# ---------------------------------------------------------------------------
# List / get
# ---------------------------------------------------------------------------


@router.get("", response_model=PaginatedResponse)
async def list_terminals(
    box: Box = Depends(get_current_box),
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    status: str | None = Query(None),
    master_id: int | None = Query(None),
) -> PaginatedResponse:
    conditions = [Terminal.box_id == box.id]
    if status is not None:
        conditions.append(Terminal.status == status)
    if master_id is not None:
        conditions.append(Terminal.master_id == master_id)

    total = await db.scalar(
        select(func.count()).select_from(Terminal).where(*conditions)
    )

    stmt = (
        select(Terminal)
        .where(*conditions)
        .order_by(Terminal.created_at.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    result = await db.execute(stmt)
    terminals = list(result.scalars().all())

    return PaginatedResponse(
        page=page,
        per_page=per_page,
        total=int(total or 0),
        items=[_to_response(t).model_dump(mode="json") for t in terminals],
    )


@router.get("/{terminal_id}", response_model=TerminalResponse)
async def get_terminal(
    terminal_id: int,
    box: Box = Depends(get_current_box),
    db: AsyncSession = Depends(get_db),
) -> TerminalResponse:
    terminal = await _load_owned_terminal(db, box, terminal_id)
    return _to_response(terminal)
