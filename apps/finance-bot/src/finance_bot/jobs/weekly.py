"""Weekly summary, Monday 08:00 (household timezone).

A restart on Monday or Tuesday still sends last week's summary; the claim
``report_deliveries.period = week:2026-W52`` makes it exactly once.
"""

from __future__ import annotations

import logging
from datetime import datetime

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finance_bot.config import Settings
from finance_bot.jobs.common import Delivery, households, target_chat
from finance_bot.services import weekly as weekly_service
from hb_core import WeekPeriod, to_local, utcnow
from hb_db.models import Household
from hb_db.repositories import drafts as drafts_repo

logger = logging.getLogger(__name__)

#: 08:00 household time on Monday.
WEEKLY_WEEKDAY = 0
WEEKLY_HOUR = 8
#: Monday and Tuesday: a phone off on Monday morning still sends on Tuesday.
CATCH_UP_WEEKDAYS = (0, 1)


async def send_weekly(
    bot: Bot,
    session: AsyncSession,
    *,
    household: Household,
    week: WeekPeriod,
    settings: Settings,
) -> Delivery:
    key = f"week:{week.key}"
    if not await drafts_repo.claim_delivery(session, household_id=household.id, period=key):
        return Delivery.SKIPPED
    target = await target_chat(session, household)
    if target is None:
        await drafts_repo.release_delivery(session, household_id=household.id, period=key)
        return Delivery.FAILED
    data = await weekly_service.build_weekly(session, household, week)
    try:
        await bot.send_message(target, weekly_service.render_weekly(data))
    except TelegramAPIError:
        logger.warning("weekly summary failed for %s/%s", household.id, key, exc_info=True)
        await drafts_repo.release_delivery(session, household_id=household.id, period=key)
        return Delivery.FAILED
    return Delivery.SENT


async def run_weekly(
    bot: Bot,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    now: datetime | None = None,
) -> int:
    moment = now or utcnow()
    sent = 0
    async with session_factory() as session:
        for household in await households(session):
            local = to_local(moment, household.timezone)
            if local.weekday() not in CATCH_UP_WEEKDAYS:
                continue
            week = WeekPeriod.from_date(local.date()).previous()
            outcome = await send_weekly(
                bot, session, household=household, week=week, settings=settings
            )
            if outcome is Delivery.SENT:
                sent += 1
            await session.commit()
    return sent
