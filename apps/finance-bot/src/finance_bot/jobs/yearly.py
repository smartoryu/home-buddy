"""Year in review on 1 January at 09:00 (household timezone).

A restart in the first seven days of January still sends it (catch-up); the claim
``year:<YYYY>`` in report_deliveries makes it exactly once.
"""

from __future__ import annotations

import logging
from datetime import datetime

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finance_bot.config import Settings
from finance_bot.jobs.common import Delivery, households, target_chat
from finance_bot.services import reporting
from finance_bot.services import yearly as yearly_service
from hb_core import YearPeriod, to_local, utcnow
from hb_db.models import Household
from hb_db.repositories import drafts as drafts_repo

logger = logging.getLogger(__name__)

#: 09:00 household time on 1 January, alongside the December monthly report.
YEARLY_HOUR = 9
CATCH_UP_DAYS = 7


async def send_yearly(
    bot: Bot,
    session: AsyncSession,
    *,
    household: Household,
    year: YearPeriod,
    settings: Settings,
) -> Delivery:
    key = f"year:{year.key}"
    if not await drafts_repo.claim_delivery(session, household_id=household.id, period=key):
        return Delivery.SKIPPED
    target = await target_chat(session, household)
    if target is None:
        await drafts_repo.release_delivery(session, household_id=household.id, period=key)
        return Delivery.FAILED
    data = await yearly_service.build_yearly(session, household, year)
    try:
        await bot.send_message(target, yearly_service.render_yearly(data))
        base_url = str(getattr(settings, "quickchart_url", "https://quickchart.io/chart"))
        image = await reporting.fetch_chart(yearly_service.chart_url(data, base_url))
        if image is not None:
            await bot.send_photo(
                target,
                BufferedInputFile(image, filename=f"tahunan-{year.key}.png"),
                caption=f"Pengeluaran per bulan {year.label}",
            )
    except TelegramAPIError:
        logger.warning("yearly review failed for %s/%s", household.id, key, exc_info=True)
        await drafts_repo.release_delivery(session, household_id=household.id, period=key)
        return Delivery.FAILED
    return Delivery.SENT


async def run_yearly(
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
            if local.month != 1 or local.day > CATCH_UP_DAYS:
                continue
            year = YearPeriod(local.year - 1)
            outcome = await send_yearly(
                bot, session, household=household, year=year, settings=settings
            )
            if outcome is Delivery.SENT:
                sent += 1
            await session.commit()
    return sent
