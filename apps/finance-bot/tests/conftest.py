"""Database fixtures for the bot's service-level tests.

Same shape as ``packages/hb-db/tests/conftest.py``: real Postgres, transaction per test, skip the
package when no database is reachable.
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
async def household(session):  # type: ignore[no-untyped-def]
    from hb_db.repositories.households import bootstrap_household

    household_row, _ = await bootstrap_household(
        session,
        telegram_id=555000111,
        display_name="Ayu",
        username="ayu",
        household_name="Rumah Ayu",
    )
    return household_row


@pytest_asyncio.fixture
async def owner(session, household):  # type: ignore[no-untyped-def]
    from sqlalchemy import select

    from hb_db.models import User

    result = await session.execute(select(User).where(User.household_id == household.id))  # type: ignore[arg-type]
    return result.scalars().one()


@pytest_asyncio.fixture
async def account(session, household):  # type: ignore[no-untyped-def]
    from sqlalchemy import select

    from hb_db.models import Account

    result = await session.execute(
        select(Account).where(Account.household_id == household.id)  # type: ignore[arg-type]
    )
    found = result.scalars().first()
    assert found is not None
    return found
