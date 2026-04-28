"""Async PostgreSQL connectivity helpers built on SQLAlchemy 2.x."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def create_engine(database_url: str) -> AsyncEngine:
    """Create a SQLAlchemy async engine for PostgreSQL.

    Parameters
    ----------
    database_url:
        SQLAlchemy URL using the asyncpg driver, e.g.
        ``postgresql+asyncpg://user:pass@host:5432/db``.
    """
    return create_async_engine(
        database_url,
        pool_size=10,
        max_overflow=5,
        echo=False,
        future=True,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Build an :class:`async_sessionmaker` bound to ``engine``."""
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
        autocommit=False,
    )


@asynccontextmanager
async def get_db_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Yield a transactional :class:`AsyncSession`.

    Commits on successful exit, rolls back on any exception, and always
    closes the session afterwards.
    """
    session = session_factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()
