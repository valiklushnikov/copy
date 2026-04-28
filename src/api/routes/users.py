"""``/api/v1/users/*`` — superadmin-only user management.

Only the superadmin (``id=1``, the first user created during setup) is
allowed to list, create, edit, or disable other users. Traders are
normally created automatically via ``POST /masters`` which builds both
the ``User`` and ``Master`` rows in one shot; this route is for managing
admin users and for emergency edits.
"""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.auth import hash_password
from src.api.deps import get_current_user, get_db
from src.common.models import User

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/v1/users", tags=["users"])

SUPERADMIN_ID = 1


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


async def require_superadmin(
    user: User = Depends(get_current_user),
) -> User:
    if user.id != SUPERADMIN_ID:
        raise HTTPException(status_code=403, detail="Only superadmin can manage users")
    return user


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class CreateUserRequest(BaseModel):
    email: str
    password: str
    name: str
    role: str = "admin"


class UpdateUserRequest(BaseModel):
    email: str | None = None
    password: str | None = None
    name: str | None = None
    status: str | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _user_dict(u: User) -> dict[str, Any]:
    return {
        "id": u.id,
        "email": u.email,
        "name": u.name,
        "role": u.role,
        "status": u.status,
        "is_superadmin": u.id == SUPERADMIN_ID,
        "created_at": u.created_at.isoformat() if u.created_at else None,
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("")
async def list_users(
    _admin: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    result = await db.execute(select(User).order_by(User.id))
    return [_user_dict(u) for u in result.scalars().all()]


@router.post("")
async def create_user(
    body: CreateUserRequest,
    _admin: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if body.role not in ("admin",):
        raise HTTPException(
            status_code=400,
            detail="Can only create admin users here. Traders are created via /masters",
        )
    existing = await db.execute(select(User).where(User.email == body.email))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=400, detail="Email already exists")

    user = User(
        email=body.email,
        password_hash=hash_password(body.password),
        name=body.name,
        role=body.role,
        status="active",
    )
    db.add(user)
    await db.flush()
    await db.refresh(user)
    return _user_dict(user)


@router.patch("/{user_id}")
async def update_user(
    user_id: int,
    body: UpdateUserRequest,
    _admin: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if user_id == SUPERADMIN_ID:
        raise HTTPException(status_code=403, detail="Cannot modify superadmin via API")
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    if body.email is not None:
        user.email = body.email
    if body.password is not None:
        user.password_hash = hash_password(body.password)
    if body.name is not None:
        user.name = body.name
    if body.status is not None:
        user.status = body.status
    return _user_dict(user)


@router.delete("/{user_id}")
async def disable_user(
    user_id: int,
    _admin: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    if user_id == SUPERADMIN_ID:
        raise HTTPException(status_code=403, detail="Cannot disable superadmin")
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    user.status = "disabled"
    return {"status": "ok"}
