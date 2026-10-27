"""Household rules, exercised without Telegram."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.services.household import (
    HouseholdError,
    clean_household_name,
    create_household_for,
    join_household,
    leave_household,
    members_overview,
)
from hb_db.repositories import households as households_repo

CODES = "123456"


async def make_household(session: AsyncSession, telegram_id: int = 1001, name: str = "Rumah Ayu"):
    household, owner = await create_household_for(
        session,
        telegram_id=telegram_id,
        display_name="Ayu",
        username="ayu",
        name=name,
    )
    return household, owner


async def test_create_household_trims_and_validates_names(session: AsyncSession) -> None:
    assert clean_household_name("  Rumah   Ayu  ") == "Rumah Ayu"

    with pytest.raises(HouseholdError, match="minimal 2"):
        clean_household_name("  a  ")
    with pytest.raises(HouseholdError, match="maksimal 80"):
        clean_household_name("x" * 81)


async def test_new_member_joins_straight_into_the_household(session: AsyncSession) -> None:
    household, _owner = await make_household(session)
    invite = await households_repo.create_invite(session, household_id=household.id)

    result = await join_household(
        session,
        code=invite.code,
        telegram_id=2002,
        display_name="Budi",
        username="budi",
    )

    assert result.household.id == household.id
    assert result.user.telegram_id == 2002
    assert str(result.user.role) == "member"
    assert not result.already_member

    members = await members_overview(session, household)
    assert [name for name, _, _ in members] == ["Ayu", "Budi"]


async def test_code_is_single_use(session: AsyncSession) -> None:
    household, _ = await make_household(session)
    invite = await households_repo.create_invite(session, household_id=household.id)

    await join_household(
        session, code=invite.code, telegram_id=2002, display_name="Budi", username=None
    )

    with pytest.raises(HouseholdError, match="sudah dipakai"):
        await join_household(
            session, code=invite.code, telegram_id=3003, display_name="Citra", username=None
        )


async def test_short_code_is_rejected_before_looking_it_up(session: AsyncSession) -> None:
    with pytest.raises(HouseholdError, match="6 angka"):
        await join_household(
            session, code="12ab", telegram_id=2002, display_name="Budi", username=None
        )


async def test_unknown_code_is_reported(session: AsyncSession) -> None:
    with pytest.raises(HouseholdError, match="tidak ditemukan"):
        await join_household(
            session, code="000000", telegram_id=2002, display_name="Budi", username=None
        )


async def test_existing_member_without_history_moves_and_old_household_is_removed(
    session: AsyncSession,
) -> None:
    target, _ = await make_household(session, telegram_id=1001, name="Rumah Ayu")
    old, _ = await make_household(session, telegram_id=2002, name="Rumah Budi")
    invite = await households_repo.create_invite(session, household_id=target.id)

    result = await join_household(
        session, code=invite.code, telegram_id=2002, display_name="Budi", username="budi"
    )

    assert result.household.id == target.id
    assert await session.get(type(old), old.id) is None
    assert await households_repo.count_members(session, target.id) == 2


async def test_owner_with_history_cannot_walk_away(session: AsyncSession) -> None:
    from hb_db.repositories import transactions as transactions_repo
    from hb_db.repositories.categories import resolve

    target, _ = await make_household(session, telegram_id=1001, name="Rumah Ayu")
    old, owner = await make_household(session, telegram_id=2002, name="Rumah Budi")
    account = await households_repo.default_account(session, owner)
    category = await resolve(session, old.id, "makan")
    await transactions_repo.create_transaction(
        session,
        household_id=old.id,
        created_by=owner.id,
        account_id=account.id,
        category_id=category.id,
        amount_minor=45_000,
        currency="IDR",
        occurred_at=owner.created_at,
    )

    invite = await households_repo.create_invite(session, household_id=target.id)
    with pytest.raises(HouseholdError, match="sudah punya catatan"):
        await join_household(
            session, code=invite.code, telegram_id=2002, display_name="Budi", username="budi"
        )


async def test_joining_the_same_household_is_a_no_op(session: AsyncSession) -> None:
    household, owner = await make_household(session)
    invite = await households_repo.create_invite(session, household_id=household.id)
    await households_repo.consume_invite(session, code=invite.code, user=owner)

    result = await join_household(
        session, code=invite.code, telegram_id=1001, display_name="Ayu", username="ayu"
    )
    assert result.already_member


async def test_member_can_leave_but_the_last_owner_takes_the_household(
    session: AsyncSession,
) -> None:
    household, owner = await make_household(session)
    invite = await households_repo.create_invite(session, household_id=household.id)
    joined = await join_household(
        session, code=invite.code, telegram_id=2002, display_name="Budi", username=None
    )

    await leave_household(session, joined.user)
    assert (await households_repo.get_member_by_telegram_id(session, 2002)) is None
    # The household itself survives — the owner is still in it.
    assert await households_repo.get_household(session, household.id) is not None
    assert await households_repo.count_members(session, household.id) == 1
    _ = owner


async def test_owner_leaving_alone_deletes_the_household(session: AsyncSession) -> None:
    household, owner = await make_household(session)
    await leave_household(session, owner)
    assert await households_repo.get_household(session, household.id) is None


async def test_members_overview_marks_roles_and_handles(session: AsyncSession) -> None:
    household, _ = await make_household(session)
    invite = await households_repo.create_invite(session, household_id=household.id)
    await join_household(
        session, code=invite.code, telegram_id=2002, display_name="Budi", username="budi"
    )

    rows = await members_overview(session, household)
    assert ("Ayu", "pemilik", "@ayu") in rows
    assert ("Budi", "anggota", "@budi") in rows


def test_display_name_falls_back_to_username() -> None:
    from types import SimpleNamespace

    from finance_bot.services.household import display_name_of

    assert (
        display_name_of(SimpleNamespace(first_name="Ayu", last_name="Lestari", username="a"))
        == "Ayu Lestari"
    )
    assert display_name_of(SimpleNamespace(first_name="", last_name=None, username="ayu")) == "ayu"
    assert (
        display_name_of(SimpleNamespace(first_name=None, last_name=None, username=None))
        == "Tanpa nama"
    )
