"""Daily nudge at 20:00 (household timezone): only when nobody recorded anything today.

One reminder per household per local day (claim ``nudge:<YYYY-MM-DD>``), sent to the linked
group or the owner privately. ``households.daily_nudge = false`` (/pengingat mati) turns it off.
"""

from __future__ import annotations

import logging
from datetime import datetime, time, timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finance_bot.config import Settings
from finance_bot.jobs.common import Delivery, households, target_chat
from hb_core import to_local, tz, utcnow
from hb_db.models import Household
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import transactions as transactions_repo

logger = logging.getLogger(__name__)

#: 20:00 household time.
NUDGE_HOUR = 20


def nudge_text(*, group: bool) -> str:
    example = "catat makan siang 45rb" if group else "makan siang 45rb"
    lead = "Tulis <code>{}</code>" if group else "Tulis <i>{}</i>"
    return (
        "🌙 Belum ada catatan hari ini.\nAda pengeluaran hari ini? " + lead.format(example) + " 🙂"
    )


async def send_nudge(
    bot: Bot,
    session: AsyncSession,
    *,
    household: Household,
    local_day: str,
    group: bool,
) -> Delivery:
    key = f"nudge:{local_day}"
    if not await drafts_repo.claim_delivery(session, household_id=household.id, period=key):
        return Delivery.SKIPPED
    target = await target_chat(session, household)
    if target is None:
        await drafts_repo.release_delivery(session, household_id=household.id, period=key)
        return Delivery.FAILED
    try:
        await bot.send_message(target, nudge_text(group=group))
    except TelegramAPIError:
        logger.warning("daily nudge failed for %s/%s", household.id, key, exc_info=True)
        await drafts_repo.release_delivery(session, household_id=household.id, period=key)
        return Delivery.FAILED
    return Delivery.SENT


async def run_nudges(
    bot: Bot,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    now: datetime | None = None,
) -> int:
    """Send the nudge to every household that recorded nothing today. Returns how many were sent."""
    moment = now or utcnow()
    sent = 0
    async with session_factory() as session:
        for household in await households(session):
            if not household.daily_nudge:
                continue
            zone = tz(household.timezone)
            today = to_local(moment, household.timezone).date()
            start = datetime.combine(today, time.min, tzinfo=zone)
            end = start + timedelta(days=1)
            if (
                await transactions_repo.count_recorded_between(
                    session,
                    household.id,
                    start=start,
                    end=end,
                )
                > 0
            ):
                continue
            outcome = await send_nudge(
                bot,
                session,
                household=household,
                local_day=today.isoformat(),
                group=household.group_chat_id is not None,
            )
            if outcome is Delivery.SENT:
                sent += 1
            await session.commit()
    return sent
