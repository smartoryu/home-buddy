"""Database fixtures.

Tests talk to a real Postgres (the compose stack) because the interesting parts are SQL:
month windows across timezones, ``ON CONFLICT`` claims, ``NULLS NOT DISTINCT`` indexes.
Every test runs inside a transaction that is rolled back, so they are independent and fast.

When no database is reachable the whole package skips instead of failing — CI always has one,
a laptop without ``moon run compose:up`` does not.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from hb_db.base import (
    create_all,
    create_engine,
    create_session_factory,
    drop_all,
)
from hb_db.models import Account, Household, User
from hb_db.repositories.households import bootstrap_household
from hb_db.testing import ensure_database, test_database_url

#: Never the dev database: the fixtures drop the schema.
TEST_DATABASE_URL = test_database_url()


@pytest_asyncio.fixture(scope="session")
async def engine() -> AsyncIterator[AsyncEngine]:
    ensure_database(TEST_DATABASE_URL)
    eng = create_engine(TEST_DATABASE_URL)
    try:
        async with eng.connect() as conn:
            await conn.exec_driver_sql("select 1")
    except Exception as exc:
        await eng.dispose()
        pytest.skip(f"no Postgres at {TEST_DATABASE_URL}: {exc}")

    await drop_all(eng)
    await create_all(eng)
    yield eng
    await drop_all(eng)
    await eng.dispose()


@pytest_asyncio.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    factory = create_session_factory(engine)
    async with factory() as db_session:
        try:
            yield db_session
        finally:
            await db_session.rollback()


@pytest_asyncio.fixture
async def household(session: AsyncSession) -> Household:
    household_row, _ = await bootstrap_household(
        session,
        telegram_id=555000111,
        display_name="Ayu",
        username="ayu",
        household_name="Rumah Ayu",
    )
    return household_row


@pytest_asyncio.fixture
async def owner(session: AsyncSession, household: Household) -> User:
    from sqlalchemy import select

    result = await session.execute(select(User).where(User.household_id == household.id))  # type: ignore[arg-type]
    return result.scalars().one()


@pytest_asyncio.fixture
async def account(session: AsyncSession, household: Household) -> Account:
    from sqlalchemy import select

    result = await session.execute(
        select(Account).where(Account.household_id == household.id)  # type: ignore[arg-type]
    )
    found = result.scalars().first()
    assert found is not None
    return found
