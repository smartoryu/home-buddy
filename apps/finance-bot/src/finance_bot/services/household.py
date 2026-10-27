"""Household operations as the handlers need them.

Kept out of the handlers so the rules are testable without Telegram:

* creating a household from a Telegram account;
* redeeming a 6-digit code, whether the person is new or already has a household;
* refusing to let an owner walk away from a household that already has history;
* cleaning up a household that just lost its last member.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from hb_db.models import Household, User
from hb_db.repositories import households as households_repo
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.households import InviteError

HOUSEHOLD_NAME_MIN = 2
HOUSEHOLD_NAME_MAX = 80


class HouseholdError(Exception):
    """A rule the user can fix; the message is shown verbatim."""


@dataclass(slots=True)
class JoinResult:
    user: User
    household: Household
    already_member: bool = False


def clean_household_name(raw: str) -> str:
    name = " ".join(raw.split())
    if len(name) < HOUSEHOLD_NAME_MIN:
        raise HouseholdError("Nama rumah minimal 2 karakter. Contoh: <i>Rumah Ayu</i>")
    if len(name) > HOUSEHOLD_NAME_MAX:
        raise HouseholdError(f"Nama rumah maksimal {HOUSEHOLD_NAME_MAX} karakter.")
    return name


async def create_household_for(
    session: AsyncSession,
    *,
    telegram_id: int,
    display_name: str,
    username: str | None,
    name: str,
    currency: str = "IDR",
    timezone: str = "Asia/Jakarta",
) -> tuple[Household, User]:
    clean = clean_household_name(name)
    created: tuple[Household, User] = await households_repo.bootstrap_household(
        session,
        telegram_id=telegram_id,
        display_name=display_name or "Tanpa nama",
        username=username,
        household_name=clean,
        currency=currency,
        timezone=timezone,
    )
    return created


async def join_household(
    session: AsyncSession,
    *,
    code: str,
    telegram_id: int,
    display_name: str,
    username: str | None,
) -> JoinResult:
    cleaned = "".join(ch for ch in code if ch.isdigit())
    if len(cleaned) != 6:
        raise HouseholdError(
            "Kode undangan terdiri dari 6 angka. Contoh: <code>/join 482913</code>"
        )

    user = await households_repo.get_member_by_telegram_id(session, telegram_id)

    if user is None:
        try:
            new_user, household = await households_repo.join_as_new_member(
                session,
                code=cleaned,
                telegram_id=telegram_id,
                display_name=display_name or "Tanpa nama",
                username=username,
            )
        except InviteError as exc:
            raise HouseholdError(str(exc)) from exc
        return JoinResult(user=new_user, household=household)

    invite = await households_repo.get_invite(session, cleaned)
    if invite is None:
        raise HouseholdError("Kode undangan tidak ditemukan.")
    if invite.household_id == user.household_id:
        household = await _require_household(session, user)
        return JoinResult(user=user, household=household, already_member=True)

    old_household_id = user.household_id
    was_owner = str(user.role) == "owner"
    if was_owner:
        history = await transactions_repo.count_for_household(session, old_household_id)
        if history:
            raise HouseholdError(
                "Kamu pemilik rumah yang sudah punya catatan. "
                "Pindah rumah akan menghapus catatan itu, jadi tidak aku lakukan. "
                "Kalau memang mau, hapus transaksinya dulu."
            )

    try:
        await households_repo.consume_invite(session, code=cleaned, user=user)
    except InviteError as exc:
        raise HouseholdError(str(exc)) from exc

    if was_owner and await households_repo.count_members(session, old_household_id) == 0:
        await households_repo.delete_household(session, old_household_id)

    return JoinResult(user=user, household=await _require_household(session, user))


async def leave_household(session: AsyncSession, user: User) -> None:
    """Leaving either removes the member or, for the last one, the whole household."""
    if str(user.role) == "owner":
        others = await households_repo.count_members(session, user.household_id) - 1
        if others > 0:
            raise HouseholdError(
                "Kamu pemilik rumah dan masih ada anggota lain. "
                "Keluarkan mereka dulu, atau pindahkan kepemilikan (belum tersedia)."
            )
        await households_repo.delete_household(session, user.household_id)
        return

    if await transactions_repo.count_for_user(session, user.id):
        raise HouseholdError(
            "Kamu sudah punya catatan di rumah ini, jadi keanggotaanmu tidak bisa dihapus. "
            "Catatan rumah tetap utuh; kalau kamu mau berhenti memakai bot, cukup diamkan."
        )
    await households_repo.remove_member(session, user)


async def members_overview(
    session: AsyncSession, household: Household
) -> list[tuple[str, str, str]]:
    members = await households_repo.list_members(session, household.id)
    return [
        (
            member.display_name,
            "pemilik" if str(member.role) == "owner" else "anggota",
            f"@{member.username}" if member.username else "",
        )
        for member in members
    ]


async def _require_household(session: AsyncSession, user: User) -> Household:
    household = await session.get(Household, user.household_id)
    if household is None:  # pragma: no cover - FK guarantees this
        raise HouseholdError("Rumah tidak ditemukan.")
    return household


def display_name_of(from_user: Any) -> str:
    """Telegram gives first/last name separately; fall back to the username."""
    parts = [getattr(from_user, "first_name", None), getattr(from_user, "last_name", None)]
    name = " ".join(part for part in parts if part).strip()
    return name or getattr(from_user, "username", None) or "Tanpa nama"
