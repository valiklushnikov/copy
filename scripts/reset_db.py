"""DESTRUCTIVE: drop all tables, recreate from scratch, seed superadmin.

Development only — never run in production.

Usage:
    python scripts/reset_db.py          # asks for confirmation
    python scripts/reset_db.py --yes    # skip confirmation
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.api.auth import hash_password
from src.common.config import get_settings
from src.common.database import create_engine, create_session_factory
from src.common.models import Base, User


async def reset_db(
    admin_email: str = "admin@test.com",
    admin_password: str = "admin123",
) -> None:
    settings = get_settings()
    engine = create_engine(settings.database_url)

    # 1. Drop everything
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    print("All tables dropped")

    # 2. Recreate
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    print("All tables created")

    # 3. Seed superadmin
    sf = create_session_factory(engine)
    async with sf() as session:
        admin = User(
            email=admin_email,
            password_hash=hash_password(admin_password),
            role="admin",
            name="Admin",
            status="active",
        )
        session.add(admin)
        await session.commit()
        print(f"Superadmin created: id={admin.id}, email={admin_email}")

    await engine.dispose()
    print("Reset complete!")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Reset CopyTrade database (DESTRUCTIVE)"
    )
    parser.add_argument("--yes", action="store_true", help="Skip confirmation")
    parser.add_argument("--admin-email", default="admin@test.com")
    parser.add_argument("--admin-password", default="admin123")
    args = parser.parse_args()

    if not args.yes:
        confirm = input("This will DELETE ALL DATA. Type 'yes' to confirm: ")
        if confirm != "yes":
            print("Cancelled")
            sys.exit(0)

    asyncio.run(reset_db(args.admin_email, args.admin_password))
