"""Initialize the CopyTrade database: create tables + superadmin.

Safe to run repeatedly — never drops existing tables or data.

Usage:
    python scripts/init_db.py
    python scripts/init_db.py --admin-email admin@test.com --admin-password admin123
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

# Ensure project root is importable when running as a script.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select

from src.api.auth import hash_password
from src.common.config import get_settings
from src.common.database import create_engine, create_session_factory
from src.common.models import Base, User


async def init_db(
    admin_email: str = "admin@test.com",
    admin_password: str = "admin123",
    admin_name: str = "Admin",
) -> None:
    settings = get_settings()
    engine = create_engine(settings.database_url)

    # 1. Create tables (idempotent)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    print("Tables created (or already exist)")

    # 2. Superadmin (id=1) — create only if missing
    sf = create_session_factory(engine)
    async with sf() as session:
        result = await session.execute(select(User).where(User.id == 1))
        existing = result.scalar_one_or_none()

        if existing:
            print(f"Superadmin already exists: {existing.email}")
        else:
            admin = User(
                email=admin_email,
                password_hash=hash_password(admin_password),
                role="admin",
                name=admin_name,
                status="active",
            )
            session.add(admin)
            await session.commit()
            print(f"Superadmin created: id={admin.id}, email={admin_email}")

    await engine.dispose()
    print("Done!")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Initialize CopyTrade database")
    parser.add_argument("--admin-email", default="admin@test.com")
    parser.add_argument("--admin-password", default="admin123")
    parser.add_argument("--admin-name", default="Admin")
    args = parser.parse_args()

    asyncio.run(init_db(args.admin_email, args.admin_password, args.admin_name))
