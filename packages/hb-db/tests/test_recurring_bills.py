"""Recurring bills: creation rules, lookup by name, and the month helpers."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from hb_db.models import Household, User
from hb_db.repositories import bills as repo
from hb_db.repositories import transactions as tx_repo
from hb_db.repositories.categories import resolve


async def test_create_list_and_find_a_bill(
    session: AsyncSession, household: Household, owner: User
) -> None:
    category = await resolve(session, household.id, "tagihan")
    bill = await repo.create_bill(
        session,
        household_id=household.id,
        name="  Listrik ",
        amount_minor=450_000,
        category_id=category.id,
        day_of_month=20,
        created_by=owner.id,
    )

    assert bill.name == "Listrik"
    assert [b.id for b in await repo.list_bills(session, household.id)] == [bill.id]
    found = await repo.find_bill_by_name(session, household.id, "LISTRIK")
    assert found is not None and found.id == bill.id
    assert await repo.find_bill_by_name(session, household.id, "air") is None


async def test_a_second_bill_with_the_same_name_is_refused(
    session: AsyncSession, household: Household
) -> None:
    category = await resolve(session, household.id, "tagihan")
    await repo.create_bill(
        session,
        household_id=household.id,
        name="Internet",
        amount_minor=300_000,
        category_id=category.id,
        day_of_month=5,
    )

    with pytest.raises(repo.BillError, match="sudah ada"):
        await repo.create_bill(
            session,
            household_id=household.id,
            name="internet",
            amount_minor=100_000,
            category_id=category.id,
            day_of_month=6,
        )


async def test_bad_input_is_refused(session: AsyncSession, household: Household) -> None:
    category = await resolve(session, household.id, "tagihan")
    with pytest.raises(repo.BillError):
        await repo.create_bill(
            session,
            household_id=household.id,
            name="Air",
            amount_minor=0,
            category_id=category.id,
            day_of_month=1,
        )
    with pytest.raises(repo.BillError):
        await repo.create_bill(
            session,
            household_id=household.id,
            name="Air",
            amount_minor=10_000,
            category_id=category.id,
            day_of_month=32,
        )
    with pytest.raises(repo.BillError):
        await repo.create_bill(
            session,
            household_id=household.id,
            name="   ",
            amount_minor=10_000,
            category_id=category.id,
            day_of_month=1,
        )


async def test_delete_bill_removes_it_from_the_list(
    session: AsyncSession, household: Household
) -> None:
    category = await resolve(session, household.id, "tagihan")
    bill = await repo.create_bill(
        session,
        household_id=household.id,
        name="Air",
        amount_minor=80_000,
        category_id=category.id,
        day_of_month=10,
    )
    await repo.delete_bill(session, bill)

    assert await repo.list_bills(session, household.id) == []
    assert await repo.get_bill(session, bill.id) is None


async def test_bill_paid_between_follows_the_linked_transaction(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    account = owner.default_account_id
    assert account is not None
    category = await resolve(session, household.id, "tagihan")
    bill = await repo.create_bill(
        session,
        household_id=household.id,
        name="Listrik",
        amount_minor=450_000,
        category_id=category.id,
        day_of_month=20,
        created_by=owner.id,
    )
    start = datetime(2026, 12, 1, tzinfo=ZoneInfo("Asia/Jakarta"))
    end = datetime(2027, 1, 1, tzinfo=ZoneInfo("Asia/Jakarta"))
    assert (
        await tx_repo.bill_paid_between(session, household.id, bill.id, start=start, end=end)
        is False
    )

    await tx_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=owner.id,
        account_id=account,
        category_id=category.id,
        amount_minor=450_000,
        currency="IDR",
        occurred_at=datetime(2026, 12, 19, 9, tzinfo=ZoneInfo("Asia/Jakarta")),
        merchant="Listrik",
        recurring_bill_id=bill.id,
    )
    assert (
        await tx_repo.bill_paid_between(session, household.id, bill.id, start=start, end=end)
        is True
    )
    # next month it is due again
    next_start = datetime(2027, 1, 1, tzinfo=ZoneInfo("Asia/Jakarta"))
    next_end = datetime(2027, 2, 1, tzinfo=ZoneInfo("Asia/Jakarta"))
    assert (
        await tx_repo.bill_paid_between(
            session, household.id, bill.id, start=next_start, end=next_end
        )
        is False
    )
