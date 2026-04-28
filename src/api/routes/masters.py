"""``/api/v1/masters/*`` (admin) and ``/api/v1/strategies`` (box) routes.

Admin flow:
  * ``POST /masters`` — create a new master strategy.
  * ``GET  /masters`` — paginated list of every master.
  * ``POST /masters/box-access`` — upsert a ``box_masters`` link.
  * ``GET  /masters/{id}`` — master detail (no ``agent_key_encrypted``).
  * ``PATCH /masters/{id}`` — partial update.

Box flow:
  * ``GET /strategies`` — only masters the calling box is allowed to use.

``agent_key`` is plaintext only at the wire boundary — it's encrypted
via :func:`src.common.crypto.encrypt_key` before being written to the
database and never echoed back in responses.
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

from src.api.auth import hash_password
from src.api.deps import get_current_box, get_db, require_admin, require_trader
from src.common.crypto import encrypt_key
from src.common.models import Box, BoxMaster, Master, User
from src.common.schemas import MasterStrategyResponse, PaginatedResponse

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/v1", tags=["masters"])

KEY_TTL_DAYS = 180


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class CreateMasterRequest(BaseModel):
    # Trader account (created automatically)
    email: str
    password: str
    trader_name: str
    # Strategy
    name: str  # strategy name
    # Wallet (optional — trader fills in later via /me/wallet)
    wallet_address: str | None = None
    agent_address: str | None = None
    agent_key: str | None = None
    # Settings
    deposit: float = 100
    leverage: int = Field(default=5, ge=1)
    profit: float = 15


class UpdateMasterRequest(BaseModel):
    name: str | None = None
    wallet_address: str | None = None
    agent_address: str | None = None
    agent_key: str | None = None  # plaintext — re-encrypted if provided
    deposit: float | None = None
    leverage: int | None = Field(default=None, ge=1)
    profit: float | None = None
    status: str | None = None  # "active" / "disabled"


class BoxMasterRequest(BaseModel):
    box_id: int
    master_id: int
    status: str = "active"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _encryption_key() -> str:
    from src.api import deps as api_deps

    settings = api_deps._settings
    key = getattr(settings, "encryption_key", None)
    if not key:
        raise HTTPException(status_code=500, detail="encryption_key not configured")
    return key


def _master_admin_dict(m: Master) -> dict[str, Any]:
    """Serialize a Master for admin-facing responses (no encrypted key)."""
    return {
        "id": m.id,
        "user_id": m.user_id,
        "name": m.name,
        "wallet_address": m.wallet_address,
        "agent_address": m.agent_address,
        "agent_key_expires_at": (
            m.agent_key_expires_at.isoformat() if m.agent_key_expires_at else None
        ),
        "status": m.status,
        "deposit": str(m.deposit),
        "leverage": m.leverage,
        "profit": str(m.profit),
    }


def _to_strategy(m: Master) -> MasterStrategyResponse:
    return MasterStrategyResponse(
        id=m.id,
        name=m.name,
        status=m.status,
        deposit=str(m.deposit),
        leverage=m.leverage,
        profit=str(m.profit),
    )


# ---------------------------------------------------------------------------
# Admin: create / list
# ---------------------------------------------------------------------------


@router.post("/masters")
async def create_master(
    body: CreateMasterRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    # Check email uniqueness
    existing = await db.execute(select(User).where(User.email == body.email))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=400, detail="Email already exists")

    # Create trader user
    user = User(
        email=body.email,
        password_hash=hash_password(body.password),
        role="trader",
        name=body.trader_name,
        status="active",
    )
    db.add(user)
    await db.flush()

    now = datetime.now(timezone.utc)
    has_wallet = bool(body.agent_key and body.wallet_address and body.agent_address)

    master = Master(
        user_id=user.id,
        name=body.name,
        wallet_address=body.wallet_address or "",
        agent_address=body.agent_address or "",
        agent_key_encrypted=(
            encrypt_key(body.agent_key, _encryption_key()) if body.agent_key else ""
        ),
        agent_key_expires_at=(
            now + timedelta(days=KEY_TTL_DAYS) if has_wallet else None
        ),
        status="active" if has_wallet else "disabled",
        deposit=Decimal(str(body.deposit)),
        leverage=body.leverage,
        profit=Decimal(str(body.profit)),
    )
    db.add(master)
    await db.flush()
    await db.refresh(master)

    log.info("master_created", master_id=master.id, user_id=user.id)
    return _master_admin_dict(master)


@router.get("/masters", response_model=PaginatedResponse)
async def list_masters(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    status: str | None = Query(None),
) -> PaginatedResponse:
    conditions = []
    if status is not None:
        conditions.append(Master.status == status)

    total = await db.scalar(
        select(func.count()).select_from(Master).where(*conditions)
    )

    stmt = (
        select(Master)
        .where(*conditions)
        .order_by(Master.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    result = await db.execute(stmt)
    masters = list(result.scalars().all())

    return PaginatedResponse(
        page=page,
        per_page=per_page,
        total=int(total or 0),
        items=[_master_admin_dict(m) for m in masters],
    )


# ---------------------------------------------------------------------------
# Admin: box access upsert
# (Must be declared BEFORE /masters/{id} so the literal path wins.)
# ---------------------------------------------------------------------------


@router.post("/masters/box-access")
async def set_box_access(
    body: BoxMasterRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    # Validate both sides of the link exist.
    if await db.get(Box, body.box_id) is None:
        raise HTTPException(status_code=404, detail="Box not found")
    if await db.get(Master, body.master_id) is None:
        raise HTTPException(status_code=404, detail="Master not found")

    existing = await db.execute(
        select(BoxMaster).where(
            BoxMaster.box_id == body.box_id,
            BoxMaster.master_id == body.master_id,
        )
    )
    row = existing.scalar_one_or_none()
    if row is None:
        db.add(
            BoxMaster(
                box_id=body.box_id,
                master_id=body.master_id,
                status=body.status,
            )
        )
        action = "created"
    else:
        row.status = body.status
        action = "updated"

    log.info(
        "box_access_set",
        box_id=body.box_id,
        master_id=body.master_id,
        status=body.status,
        action=action,
    )
    return {"status": "ok", "action": action}


# ---------------------------------------------------------------------------
# Admin: detail / update
# ---------------------------------------------------------------------------


@router.get("/masters/{master_id}")
async def get_master(
    master_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    master = await db.get(Master, master_id)
    if master is None:
        raise HTTPException(status_code=404, detail="Master not found")
    return _master_admin_dict(master)


@router.patch("/masters/{master_id}")
async def update_master(
    master_id: int,
    body: UpdateMasterRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    master = await db.get(Master, master_id)
    if master is None:
        raise HTTPException(status_code=404, detail="Master not found")

    updates = body.model_dump(exclude_unset=True)
    if "name" in updates and updates["name"] is not None:
        master.name = updates["name"]
    if "wallet_address" in updates and updates["wallet_address"] is not None:
        master.wallet_address = updates["wallet_address"]
    if "agent_address" in updates and updates["agent_address"] is not None:
        master.agent_address = updates["agent_address"]
    if "agent_key" in updates and updates["agent_key"] is not None:
        master.agent_key_encrypted = encrypt_key(updates["agent_key"], _encryption_key())
        master.agent_key_expires_at = datetime.now(timezone.utc) + timedelta(days=KEY_TTL_DAYS)
    if "deposit" in updates and updates["deposit"] is not None:
        master.deposit = Decimal(str(updates["deposit"]))
    if "leverage" in updates and updates["leverage"] is not None:
        master.leverage = int(updates["leverage"])
    if "profit" in updates and updates["profit"] is not None:
        master.profit = Decimal(str(updates["profit"]))
    if "status" in updates and updates["status"] is not None:
        master.status = updates["status"]

    await db.flush()
    await db.refresh(master)

    log.info("master_updated", master_id=master_id, fields=list(updates.keys()))
    return _master_admin_dict(master)


# ---------------------------------------------------------------------------
# Box: strategies
# ---------------------------------------------------------------------------


@router.get("/strategies", response_model=list[MasterStrategyResponse])
async def list_strategies(
    box: Box = Depends(get_current_box),
    db: AsyncSession = Depends(get_db),
) -> list[MasterStrategyResponse]:
    """List every active master the calling box is subscribed to."""
    stmt = (
        select(Master)
        .join(BoxMaster, BoxMaster.master_id == Master.id)
        .where(
            BoxMaster.box_id == box.id,
            BoxMaster.status == "active",
            Master.status == "active",
        )
        .order_by(Master.id)
    )
    result = await db.execute(stmt)
    masters = list(result.scalars().all())
    return [_to_strategy(m) for m in masters]


# ---------------------------------------------------------------------------
# Trader: configure own wallet
# ---------------------------------------------------------------------------


class UpdateWalletRequest(BaseModel):
    wallet_address: str
    agent_address: str
    agent_key: str


@router.patch("/masters/me/wallet")
async def update_my_wallet(
    body: UpdateWalletRequest,
    user: User = Depends(require_trader),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Trader configures their own agent wallet."""
    result = await db.execute(
        select(Master).where(
            Master.user_id == user.id,
        )
    )
    master = result.scalar_one_or_none()
    if master is None:
        raise HTTPException(status_code=400, detail="No master account linked")

    master.wallet_address = body.wallet_address
    master.agent_address = body.agent_address
    master.agent_key_encrypted = encrypt_key(body.agent_key, _encryption_key())
    master.agent_key_expires_at = datetime.now(timezone.utc) + timedelta(days=KEY_TTL_DAYS)

    if master.status == "disabled" and master.wallet_address:
        master.status = "active"

    return {"status": "ok"}
