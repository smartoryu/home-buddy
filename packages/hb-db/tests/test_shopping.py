"""Shopping-list sessions: one open per household, soft-removed items, pricing, closing."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import ShoppingSessionStatus
from hb_db.models import Household, User
from hb_db.repositories import shopping as repo


async def test_open_session_is_idempotent(
    session: AsyncSession, household: Household, owner: User
) -> None:
    first = await repo.open_session(session, household_id=household.id, opened_by=owner.id)
    second = await repo.open_session(session, household_id=household.id, opened_by=owner.id)

    assert first.id == second.id
    assert first.status == ShoppingSessionStatus.OPEN
    assert await repo.get_open_session(session, household.id) is not None


async def test_the_database_refuses_a_second_open_session(
    session: AsyncSession, household: Household
) -> None:
    from hb_db.models import ShoppingSession

    await repo.open_session(session, household_id=household.id, opened_by=None)
    session.add(ShoppingSession(household_id=household.id, status=ShoppingSessionStatus.OPEN))
    with pytest.raises(IntegrityError):
        await session.flush()
    await session.rollback()


async def test_items_add_remove_and_price(
    session: AsyncSession, household: Household, owner: User
) -> None:
    row = await repo.open_session(session, household_id=household.id, opened_by=owner.id)
    egg = await repo.add_item(
        session, session_id=row.id, name=" Telur ", qty=Decimal(2), added_by=owner.id
    )
    milk = await repo.add_item(session, session_id=row.id, name="Susu", added_by=owner.id)

    assert [i.name for i in await repo.items_of(session, row.id)] == ["Telur", "Susu"]
    assert egg.position < milk.position
    assert egg.qty == Decimal(2)
    assert egg.unit_amount_minor is None and egg.bought is False

    priced = await repo.set_item_price(session, egg, unit_amount_minor=15_000)
    assert priced.unit_amount_minor == 15_000
    assert priced.total_amount_minor == 30_000  # qty 2 x 15rb
    assert priced.bought is True

    removed = await repo.remove_item(session, milk)
    assert removed.removed_at is not None
    assert [i.name for i in await repo.items_of(session, row.id)] == ["Telur"]
    assert [i.name for i in await repo.items_of(session, row.id, include_removed=True)] == [
        "Telur",
        "Susu",
    ]


async def test_closing_frees_the_slot_for_a_new_session(
    session: AsyncSession, household: Household
) -> None:
    first = await repo.open_session(session, household_id=household.id, opened_by=None)
    await repo.close_session(session, first, store=" Pasar ", transaction_id=None)

    assert first.status == ShoppingSessionStatus.CLOSED
    assert first.store == "Pasar"
    assert first.closed_at is not None
    assert await repo.get_open_session(session, household.id) is None

    second = await repo.open_session(session, household_id=household.id, opened_by=None)
    assert second.id != first.id


async def test_find_item_by_name_is_case_insensitive(
    session: AsyncSession, household: Household
) -> None:
    row = await repo.open_session(session, household_id=household.id, opened_by=None)
    await repo.add_item(session, session_id=row.id, name="Sabun Cuci")

    found = await repo.find_item_by_name(session, row.id, "sabun cuci")
    assert found is not None and found.name == "Sabun Cuci"
    assert await repo.find_item_by_name(session, row.id, "roti") is None
