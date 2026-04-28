"""``/api/v1/instruments/*`` — admin CRUD for trading instruments.

Admins manage the per-coin catalog (BTC, ETH, SOL, ...) and grant each
master access to a subset of instruments via ``master_instruments``.
The coordinator's Redis ``meta:<coin>`` cache is kept in sync on every
create / update so the hot path (``task_generator``, ``trading``) stays
cheap.
"""

from __future__ import annotations

from typing import Any

import orjson
import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_db, get_hl_client, get_redis, require_admin
from src.common.models import Instrument, Master, MasterInstrument, User
from src.common.schemas import PaginatedResponse

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/v1/instruments", tags=["instruments"])


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class CreateInstrumentRequest(BaseModel):
    coin: str
    asset_index: int = Field(ge=0)
    sz_decimals: int = Field(default=5, ge=0)
    max_leverage: int = Field(default=20, ge=1)


class UpdateInstrumentRequest(BaseModel):
    sz_decimals: int | None = Field(default=None, ge=0)
    max_leverage: int | None = Field(default=None, ge=1)
    status: str | None = None  # "active" / "disabled"


class AssignInstrumentRequest(BaseModel):
    master_id: int
    instrument_id: int



# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_dict(i: Instrument) -> dict[str, Any]:
    return {
        "id": i.id,
        "coin": i.coin,
        "asset_index": i.asset_index,
        "sz_decimals": i.sz_decimals,
        "max_leverage": i.max_leverage,
        "status": i.status,
    }


async def _write_meta(redis: Any, instrument: Instrument) -> None:
    """Mirror the instrument into the ``meta:<coin>`` Redis cache."""
    payload = orjson.dumps(
        {
            "asset_index": instrument.asset_index,
            "sz_decimals": instrument.sz_decimals,
            "max_leverage": instrument.max_leverage,
        }
    )
    await redis.set(f"meta:{instrument.coin}", payload)


# ---------------------------------------------------------------------------
# Create / list
# ---------------------------------------------------------------------------


@router.post("")
async def create_instrument(
    body: CreateInstrumentRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> dict[str, Any]:
    existing = await db.execute(
        select(Instrument).where(Instrument.coin == body.coin)
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=400, detail="Instrument already exists")

    instrument = Instrument(
        coin=body.coin,
        asset_index=body.asset_index,
        sz_decimals=body.sz_decimals,
        max_leverage=body.max_leverage,
    )
    db.add(instrument)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=400, detail="Instrument already exists"
        ) from exc

    await db.refresh(instrument)
    await _write_meta(redis, instrument)

    log.info(
        "instrument_created",
        coin=instrument.coin,
        asset_index=instrument.asset_index,
    )
    return _to_dict(instrument)


@router.get("", response_model=PaginatedResponse)
async def list_instruments(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    status: str | None = Query(None),
) -> PaginatedResponse:
    conditions = []
    if status is not None:
        conditions.append(Instrument.status == status)

    total = await db.scalar(
        select(func.count()).select_from(Instrument).where(*conditions)
    )

    stmt = (
        select(Instrument)
        .where(*conditions)
        .order_by(Instrument.asset_index)
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    result = await db.execute(stmt)
    instruments = list(result.scalars().all())

    return PaginatedResponse(
        page=page,
        per_page=per_page,
        total=int(total or 0),
        items=[_to_dict(i) for i in instruments],
    )


# ---------------------------------------------------------------------------
# Search + import from Hyperliquid
# ---------------------------------------------------------------------------


@router.get("/search/{coin}")
async def search_instrument(
    coin: str,
    _admin: User = Depends(require_admin),
    hl_client: Any = Depends(get_hl_client),
) -> dict[str, Any]:
    """Look up a coin on Hyperliquid and return its meta if found."""
    meta = await hl_client.get_meta()
    universe = meta.get("universe", []) or []
    coin_upper = coin.upper()
    for i, asset in enumerate(universe):
        if asset.get("name", "").upper() == coin_upper:
            return {
                "found": True,
                "coin": asset["name"],
                "asset_index": i,
                "sz_decimals": asset.get("szDecimals", 5),
                "max_leverage": asset.get("maxLeverage", 20),
            }
    similar = [
        a["name"]
        for a in universe
        if coin_upper in a.get("name", "").upper()
    ][:5]
    return {"found": False, "query": coin, "similar": similar}


# ---------------------------------------------------------------------------
# Assign / unassign
# (Must be declared BEFORE ``/{instrument_id}`` so literal paths win.)
# ---------------------------------------------------------------------------


@router.post("/assign")
async def assign_instrument(
    body: AssignInstrumentRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if await db.get(Instrument, body.instrument_id) is None:
        raise HTTPException(status_code=404, detail="Instrument not found")
    if await db.get(Master, body.master_id) is None:
        raise HTTPException(status_code=404, detail="Master not found")

    existing = await db.execute(
        select(MasterInstrument).where(
            MasterInstrument.master_id == body.master_id,
            MasterInstrument.instrument_id == body.instrument_id,
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=400, detail="Already assigned")

    db.add(
        MasterInstrument(
            master_id=body.master_id,
            instrument_id=body.instrument_id,
        )
    )
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail="Already assigned") from exc

    log.info(
        "instrument_assigned",
        master_id=body.master_id,
        instrument_id=body.instrument_id,
    )
    return {"status": "ok"}


@router.delete("/assign")
async def unassign_instrument(
    body: AssignInstrumentRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    result = await db.execute(
        delete(MasterInstrument).where(
            MasterInstrument.master_id == body.master_id,
            MasterInstrument.instrument_id == body.instrument_id,
        )
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Assignment not found")

    log.info(
        "instrument_unassigned",
        master_id=body.master_id,
        instrument_id=body.instrument_id,
    )
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Per-master view
# ---------------------------------------------------------------------------


@router.get("/master/{master_id}")
async def list_master_instruments(
    master_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = (
        select(Instrument)
        .join(MasterInstrument, MasterInstrument.instrument_id == Instrument.id)
        .where(
            MasterInstrument.master_id == master_id,
            Instrument.status == "active",
        )
        .order_by(Instrument.asset_index)
    )
    result = await db.execute(stmt)
    instruments = list(result.scalars().all())
    return [_to_dict(i) for i in instruments]


# ---------------------------------------------------------------------------
# Detail / update
# ---------------------------------------------------------------------------


@router.get("/{instrument_id}")
async def get_instrument(
    instrument_id: int,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    instrument = await db.get(Instrument, instrument_id)
    if instrument is None:
        raise HTTPException(status_code=404, detail="Instrument not found")
    return _to_dict(instrument)


@router.patch("/{instrument_id}")
async def update_instrument(
    instrument_id: int,
    body: UpdateInstrumentRequest,
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    redis: Any = Depends(get_redis),
) -> dict[str, Any]:
    instrument = await db.get(Instrument, instrument_id)
    if instrument is None:
        raise HTTPException(status_code=404, detail="Instrument not found")

    updates = body.model_dump(exclude_unset=True)
    meta_touched = False
    if "sz_decimals" in updates and updates["sz_decimals"] is not None:
        instrument.sz_decimals = updates["sz_decimals"]
        meta_touched = True
    if "max_leverage" in updates and updates["max_leverage"] is not None:
        instrument.max_leverage = updates["max_leverage"]
        meta_touched = True
    if "status" in updates and updates["status"] is not None:
        instrument.status = updates["status"]

    await db.flush()
    await db.refresh(instrument)

    if meta_touched:
        await _write_meta(redis, instrument)

    log.info(
        "instrument_updated",
        instrument_id=instrument_id,
        fields=list(updates.keys()),
    )
    return _to_dict(instrument)
