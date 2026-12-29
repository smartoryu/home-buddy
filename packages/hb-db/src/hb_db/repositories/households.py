"""Households, members, invites and the bootstrap that makes a new household usable."""

from __future__ import annotations

import secrets
from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import MemberRole, utcnow
from hb_db.models import Account, Household, HouseholdInvite, User
from hb_db.repositories.categories import ensure_global_categories

INVITE_TTL = timedelta(hours=24)
INVITE_ATTEMPTS = 8


class InviteError(Exception):
    """Raised when a code cannot be created or consumed."""


async def create_household(
    session: AsyncSession,
    *,
    name: str,
    currency: str = "IDR",
    timezone: str = "Asia/Jakarta",
) -> Household:
    household = Household(name=name.strip()[:80] or "Rumah", currency=currency, timezone=timezone)
    session.add(household)
    await session.flush()
    return household


async def get_household(session: AsyncSession, household_id: UUID) -> Household | None:
    return await session.get(Household, household_id)


async def create_member(
    session: AsyncSession,
    *,
    household_id: UUID,
    telegram_id: int,
    display_name: str,
    username: str | None = None,
    role: MemberRole = MemberRole.MEMBER,
) -> User:
    user = User(
        household_id=household_id,
        telegram_id=telegram_id,
        display_name=display_name[:120],
        username=username[:64] if username else None,
        role=role,
    )
    session.add(user)
    await session.flush()
    return user


async def bootstrap_household(
    session: AsyncSession,
    *,
    telegram_id: int,
    display_name: str,
    username: str | None = None,
    household_name: str,
    currency: str = "IDR",
    timezone: str = "Asia/Jakarta",
) -> tuple[Household, User]:
    """Create a household, its owner, the default cash account and the category seeds."""
    household = await create_household(
        session, name=household_name, currency=currency, timezone=timezone
    )
    owner = await create_member(
        session,
        household_id=household.id,
        telegram_id=telegram_id,
        display_name=display_name,
        username=username,
        role=MemberRole.OWNER,
    )
    account = await create_account(
        session, household_id=household.id, name="Tunai", currency=currency
    )
    owner.default_account_id = account.id
    await ensure_global_categories(session)
    await session.flush()
    return household, owner


class GroupLinkError(Exception):
    """The group is already linked to another household."""


async def get_by_group_chat(session: AsyncSession, chat_id: int) -> Household | None:
    """The household whose linked group this is, or ``None``."""
    result = await session.execute(select(Household).where(Household.group_chat_id == chat_id))
    return result.scalar_one_or_none()


async def link_group(session: AsyncSession, household: Household, chat_id: int) -> Household:
    """Link a group to this household. A group belongs to at most one household."""
    owner = await get_by_group_chat(session, chat_id)
    if owner is not None and owner.id != household.id:
        raise GroupLinkError("Grup ini sudah terhubung ke rumah lain.")
    household.group_chat_id = chat_id
    session.add(household)
    await session.flush()
    return household


async def set_daily_nudge(session: AsyncSession, household: Household, enabled: bool) -> Household:
    household.daily_nudge = enabled
    session.add(household)
    await session.flush()
    return household


async def unlink_group(session: AsyncSession, household: Household) -> Household:
    household.group_chat_id = None
    session.add(household)
    await session.flush()
    return household


async def get_member_by_telegram_id(session: AsyncSession, telegram_id: int) -> User | None:
    result = await session.execute(select(User).where(User.telegram_id == telegram_id))
    return result.scalar_one_or_none()


async def list_members(session: AsyncSession, household_id: UUID) -> list[User]:
    result = await session.execute(
        select(User).where(User.household_id == household_id).order_by(User.created_at)
    )
    return list(result.scalars())


async def rename_member(
    session: AsyncSession,
    user: User,
    *,
    display_name: str | None = None,
    username: str | None = None,
) -> User:
    if display_name:
        user.display_name = display_name.strip()[:120]
    if username is not None:
        user.username = username[:64] or None
    session.add(user)
    await session.flush()
    return user


async def remove_member(session: AsyncSession, user: User) -> None:
    await session.delete(user)
    await session.flush()


async def delete_household(session: AsyncSession, household_id: UUID) -> None:
    await session.execute(delete(Household).where(Household.id == household_id))


# --------------------------------------------------------------------------- invites


def _random_code() -> str:
    # secrets, not random: a guessable code is a data leak across households.
    return f"{secrets.randbelow(1_000_000):06d}"


async def create_invite(
    session: AsyncSession,
    *,
    household_id: UUID,
    role: MemberRole = MemberRole.MEMBER,
    ttl: timedelta = INVITE_TTL,
) -> HouseholdInvite:
    """Create a single-use six-digit code, retrying on the (tiny) collision chance."""
    for _ in range(INVITE_ATTEMPTS):
        invite = HouseholdInvite(
            code=_random_code(),
            household_id=household_id,
            role=role,
            expires_at=utcnow() + ttl,
        )
        try:
            async with session.begin_nested():
                session.add(invite)
        except IntegrityError:
            continue
        return invite
    raise InviteError("could not allocate an invite code, try again")


async def count_members(session: AsyncSession, household_id: UUID) -> int:
    result = await session.execute(
        select(func.count(User.id)).where(User.household_id == household_id)
    )
    return int(result.scalar_one())


async def join_as_new_member(
    session: AsyncSession,
    *,
    code: str,
    telegram_id: int,
    display_name: str,
    username: str | None = None,
) -> tuple[User, Household]:
    """Redeem a code for someone the bot has never seen, without a placeholder household.

    Locks the invite first, so the same code cannot be used twice concurrently.
    """
    normalized = "".join(ch for ch in code if ch.isdigit())
    result = await session.execute(
        select(HouseholdInvite).where(HouseholdInvite.code == normalized).with_for_update()
    )
    invite = result.scalar_one_or_none()
    if invite is None:
        raise InviteError("Kode undangan tidak ditemukan.")
    if invite.used_by is not None:
        raise InviteError("Kode undangan ini sudah dipakai.")
    if invite.expires_at <= utcnow():
        raise InviteError("Kode undangan sudah kedaluwarsa. Minta kode baru ke pemilik rumah.")

    user = await create_member(
        session,
        household_id=invite.household_id,
        telegram_id=telegram_id,
        display_name=display_name,
        username=username,
        role=invite.role,
    )
    invite.used_by = user.id
    invite.used_at = utcnow()
    session.add(invite)
    await session.flush()

    household = await session.get(Household, invite.household_id)
    if household is None:  # pragma: no cover - cascade would have removed the invite too
        raise InviteError("Rumah tujuan tidak ditemukan.")
    return user, household


async def get_invite(session: AsyncSession, code: str) -> HouseholdInvite | None:
    normalized = "".join(ch for ch in code if ch.isdigit())
    if len(normalized) != 6:
        return None
    result = await session.execute(
        select(HouseholdInvite).where(HouseholdInvite.code == normalized)
    )
    return result.scalar_one_or_none()


async def consume_invite(session: AsyncSession, *, code: str, user: User) -> HouseholdInvite:
    """Redeem a code for ``user``, moving them into the invite's household.

    Locks the row so two members cannot redeem the same code at the same moment.
    """
    normalized = "".join(ch for ch in code if ch.isdigit())
    result = await session.execute(
        select(HouseholdInvite).where(HouseholdInvite.code == normalized).with_for_update()
    )
    invite = result.scalar_one_or_none()

    if invite is None:
        raise InviteError("Kode undangan tidak ditemukan.")
    if invite.used_by is not None:
        raise InviteError("Kode undangan ini sudah dipakai.")
    if invite.expires_at <= utcnow():
        raise InviteError("Kode undangan sudah kedaluwarsa. Minta kode baru ke pemilik rumah.")

    invite.used_by = user.id
    invite.used_at = utcnow()
    user.household_id = invite.household_id
    user.role = invite.role
    session.add_all([invite, user])
    await session.flush()
    return invite


async def note_failed_invite_attempt(session: AsyncSession, code: str) -> None:
    """Count misses so brute force shows up in the data, not just in the logs."""
    invite = await get_invite(session, code)
    if invite is not None:
        invite.attempts += 1
        session.add(invite)
        await session.flush()


# --------------------------------------------------------------------------- accounts


async def create_account(
    session: AsyncSession,
    *,
    household_id: UUID,
    name: str,
    kind: str = "cash",
    currency: str = "IDR",
    opening_balance_minor: int = 0,
) -> Account:
    account = Account(
        household_id=household_id,
        name=name.strip()[:60],
        kind=kind,
        currency=currency,
        opening_balance_minor=opening_balance_minor,
    )
    session.add(account)
    await session.flush()
    return account


async def list_accounts(
    session: AsyncSession, household_id: UUID, *, include_archived: bool = False
) -> list[Account]:
    statement = select(Account).where(Account.household_id == household_id)
    if not include_archived:
        statement = statement.where(Account.is_archived.is_(False))
    result = await session.execute(statement.order_by(Account.created_at))
    return list(result.scalars())


async def get_account(session: AsyncSession, account_id: UUID) -> Account | None:
    return await session.get(Account, account_id)


async def default_account(session: AsyncSession, user: User) -> Account:
    """The member's chosen account, else their household's first one."""
    if user.default_account_id is not None:
        account = await session.get(Account, user.default_account_id)
        if account is not None:
            return account
    accounts = await list_accounts(session, user.household_id)
    if not accounts:
        square = await create_account(session, household_id=user.household_id, name="Tunai")
        user.default_account_id = square.id
        return square
    user.default_account_id = accounts[0].id
    return accounts[0]


async def archive_account(session: AsyncSession, account: Account) -> None:
    account.is_archived = True
    session.add(account)
    await session.flush()
