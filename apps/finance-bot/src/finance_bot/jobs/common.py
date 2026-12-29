"""Bits every scheduled job shares: the delivery outcome, household iteration, where to send."""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hb_db.models import Household, User


class Delivery(StrEnum):
    SENT = "sent"
    SKIPPED = "skipped"  # another run already claimed this household/period, or nothing to send
    FAILED = "failed"  # claim released, retry next time


async def households(session: AsyncSession) -> list[Household]:
    result = await session.execute(select(Household).order_by(Household.created_at))
    rows: list[Household] = list(result.scalars())
    return rows


async def owner_of(session: AsyncSession, household: Household) -> User | None:
    # SQLModel annotates columns with their value types, so mypy reads these as plain bools.
    result = await session.execute(
        select(User).where(
            User.household_id == household.id,
            User.role == "owner",
        )
    )
    found: User | None = result.scalars().first()
    return found


async def target_chat(session: AsyncSession, household: Household) -> int | None:
    """Where a household's messages go: the linked group, else the owner privately."""
    if household.group_chat_id is not None:
        return int(household.group_chat_id)
    owner = await owner_of(session, household)
    return owner.telegram_id if owner is not None else None
