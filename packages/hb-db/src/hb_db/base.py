"""Engine and session plumbing.

One async engine per process, a session per Telegram update (the middleware owns it), and the
same URL for Alembic. ``psycopg`` (v3) is the only driver, so sync and async use the identical
DSN — nothing to rewrite between migrations and the bot.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlmodel import SQLModel

DEFAULT_DATABASE_URL = "postgresql+psycopg://homebuddy:homebuddy@127.0.0.1:5433/homebuddy"


def database_url() -> str:
    """Resolve the DSN, defaulting to the local compose stack."""
    return os.environ.get("DATABASE_URL") or DEFAULT_DATABASE_URL


def create_engine(url: str | None = None, *, echo: bool = False) -> AsyncEngine:
    """Pool sized for the 1 GB VPS: five connections is already more than the bot needs."""
    return create_async_engine(
        url or database_url(),
        echo=echo,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=2,
        pool_recycle=1800,
        connect_args={"application_name": "home-buddy"},
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)


@asynccontextmanager
async def session_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Commit on success, roll back on anything else, always close."""
    session = factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def create_all(engine: AsyncEngine) -> None:
    """Create the schema from the models — tests only; production uses Alembic."""
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)


async def drop_all(engine: AsyncEngine) -> None:
    """Drop the schema — tests only.

    ``alembic_version`` is dropped too: it is not part of the SQLModel metadata, so leaving it
    behind makes the next ``alembic upgrade head`` believe the database is already migrated and
    silently create nothing.
    """
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.drop_all)
        await conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version CASCADE")
