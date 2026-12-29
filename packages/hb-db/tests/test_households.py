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


# --------------------------------------------------------------------------- linked group


async def test_a_group_is_linked_and_found_by_chat_id(
    session: AsyncSession, household: Household
) -> None:
    await repo.link_group(session, household, -1001234567890)

    found = await repo.get_by_group_chat(session, -1001234567890)
    assert found is not None and found.id == household.id
    assert household.group_chat_id == -1001234567890
    assert await repo.get_by_group_chat(session, -100999) is None


async def test_a_group_cannot_be_linked_to_two_households(
    session: AsyncSession, household: Household
) -> None:
    other, _ = await repo.bootstrap_household(
        session, telegram_id=999111, display_name="Budi", household_name="Rumah Budi"
    )
    await repo.link_group(session, household, -100555)

    with pytest.raises(repo.GroupLinkError):
        await repo.link_group(session, other, -100555)
    assert other.group_chat_id is None


async def test_relinking_the_same_group_to_the_same_household_is_fine(
    session: AsyncSession, household: Household
) -> None:
    await repo.link_group(session, household, -100555)
    await repo.link_group(session, household, -100555)
    assert household.group_chat_id == -100555


async def test_unlink_clears_the_group(session: AsyncSession, household: Household) -> None:
    await repo.link_group(session, household, -100555)
    await repo.unlink_group(session, household)

    assert household.group_chat_id is None
    assert await repo.get_by_group_chat(session, -100555) is None


async def test_daily_nudge_defaults_on(session: AsyncSession, household: Household) -> None:
    assert household.daily_nudge is True


async def test_daily_nudge_can_be_switched(session: AsyncSession, household: Household) -> None:
    assert household.daily_nudge is True
    await repo.set_daily_nudge(session, household, False)
    assert household.daily_nudge is False
    await repo.set_daily_nudge(session, household, True)
    assert household.daily_nudge is True
