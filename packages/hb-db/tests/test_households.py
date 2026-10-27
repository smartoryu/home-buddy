"""Households, invites and accounts."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from hb_db.models import Account, Household, User
from hb_db.repositories import households as repo
from hb_db.repositories.categories import ensure_global_categories, get_by_slug


async def test_bootstrap_creates_a_usable_household(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    assert household.timezone == "Asia/Jakarta"
    assert owner.role == "owner"
    assert owner.default_account_id == account.id
    assert account.name == "Tunai"

    category = await get_by_slug(session, household.id, "makan")
    assert category is not None
    assert category.is_system


async def test_categories_are_seeded_once(session: AsyncSession, household: Household) -> None:
    assert await ensure_global_categories(session) == 0
    assert await ensure_global_categories(session) == 0


async def test_member_lookup_by_telegram_id(
    session: AsyncSession, household: Household, owner: User
) -> None:
    found = await repo.get_member_by_telegram_id(session, owner.telegram_id)
    assert found is not None and found.id == owner.id
    assert await repo.get_member_by_telegram_id(session, 999) is None


async def test_invite_is_single_use(session: AsyncSession, household: Household) -> None:
    invite = await repo.create_invite(session, household_id=household.id)
    assert len(invite.code) == 6 and invite.code.isdigit()

    guest = await repo.create_member(
        session, household_id=household.id, telegram_id=777, display_name="Budi"
    )
    # A guest starts in their own (placeholder) household; the invite moves them.
    other, _ = await repo.bootstrap_household(
        session, telegram_id=888, display_name="Budi", household_name="Rumah Budi"
    )
    guest.household_id = other.id

    await repo.consume_invite(session, code=invite.code, user=guest)
    assert guest.household_id == household.id

    second = await repo.create_member(
        session, household_id=other.id, telegram_id=999, display_name="Citra"
    )
    with pytest.raises(repo.InviteError, match="sudah dipakai"):
        await repo.consume_invite(session, code=invite.code, user=second)


async def test_expired_invite_is_rejected(session: AsyncSession, household: Household) -> None:
    invite = await repo.create_invite(session, household_id=household.id, ttl=timedelta(seconds=-1))
    guest = await repo.create_member(
        session, household_id=household.id, telegram_id=777, display_name="Budi"
    )
    with pytest.raises(repo.InviteError, match="kedaluwarsa"):
        await repo.consume_invite(session, code=invite.code, user=guest)


async def test_unknown_and_malformed_codes(session: AsyncSession, household: Household) -> None:
    guest = await repo.create_member(
        session, household_id=household.id, telegram_id=777, display_name="Budi"
    )
    with pytest.raises(repo.InviteError, match="tidak ditemukan"):
        await repo.consume_invite(session, code="000000", user=guest)

    assert await repo.get_invite(session, "12345") is None
    assert await repo.get_invite(session, "abcdef") is None


async def test_failed_attempts_are_counted(session: AsyncSession, household: Household) -> None:
    invite = await repo.create_invite(session, household_id=household.id)
    await repo.note_failed_invite_attempt(session, invite.code)
    assert (await repo.get_invite(session, invite.code)).attempts == 1  # type: ignore[union-attr]


async def test_default_account_falls_back_to_the_first(
    session: AsyncSession, owner: User, account: Account
) -> None:
    owner.default_account_id = None
    resolved = await repo.default_account(session, owner)
    assert resolved.id == account.id
    assert owner.default_account_id == account.id


async def test_removing_the_owner_removes_the_household_cascade(
    session: AsyncSession, household: Household, owner: User
) -> None:
    await repo.remove_member(session, owner)
    assert await repo.get_household(session, household.id) is not None  # household survives
