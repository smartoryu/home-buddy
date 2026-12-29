"""Monthly reports on a schedule — and exactly once.

The cron fires at 09:00 in the household's timezone on the 1st. Idempotency is not a flag in
memory: the job *claims* ``(household_id, period)`` in ``report_deliveries`` before sending, so a
restart, a double-scheduled job or two replicas still produce one report. If sending fails the
claim is released, and the next run within the catch-up window retries.
"""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finance_bot.config import Settings
from finance_bot.jobs.common import Delivery, households, owner_of
from finance_bot.services import reporting
from hb_core import MonthPeriod, to_local, utcnow
from hb_db.models import Household
from hb_db.repositories import drafts as drafts_repo

logger = logging.getLogger(__name__)

REPORT_HOUR = 9
CATCH_UP_DAYS = 3


def previous_period(now: datetime, tz_name: str) -> MonthPeriod:
    return MonthPeriod.from_date(to_local(now, tz_name).date()).previous()


async def send_report(
    bot: Bot,
    session: AsyncSession,
    *,
    household: Household,
    period: MonthPeriod,
    settings: Settings,
    chat_id: int | None = None,
) -> Delivery:
    """Send one household's report. The caller commits whatever this leaves behind."""
    if not await drafts_repo.claim_delivery(session, household_id=household.id, period=period):
        logger.info("report %s/%s already delivered", household.id, period.key)
        return Delivery.SKIPPED

    target = chat_id
    if target is None:
        # A linked family group gets the report; otherwise (or with no group) the owner privately.
        target = household.group_chat_id
    if target is None:
        owner = await owner_of(session, household)
        if owner is None:
            logger.warning("household %s has no owner, skipping report", household.id)
            await drafts_repo.release_delivery(session, household_id=household.id, period=period)
            return Delivery.FAILED
        target = owner.telegram_id

    try:
        await reporting.deliver(
            bot,
            target,
            household=household,
            period=period,
            session=session,
            settings=settings,
            include_csv=True,
            header="📬 Laporan bulan lalu",
        )
    except TelegramAPIError:
        logger.warning(
            "could not deliver report for %s/%s, releasing the claim",
            household.id,
            period.key,
            exc_info=True,
        )
        await drafts_repo.release_delivery(session, household_id=household.id, period=period)
        return Delivery.FAILED
    return Delivery.SENT


async def run_monthly(
    bot: Bot,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    now: datetime | None = None,
    household_id: object | None = None,
) -> int:
    """Deliver last month's report to every household. Returns how many were sent."""
    moment = now or utcnow()
    sent = 0
    async with session_factory() as session:
        for household in await households(session):
            if household_id is not None and household.id != household_id:
                continue
            period = previous_period(moment, household.timezone)
            outcome = await send_report(
                bot, session, household=household, period=period, settings=settings
            )
            if outcome is Delivery.SENT:
                sent += 1
            # Commit either way: a claim that was earned, or one that was released, must persist.
            await session.commit()
    return sent


async def catch_up(
    bot: Bot,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    now: datetime | None = None,
) -> int:
    """If the bot was down on the 1st, still send — but only for a few days."""
    moment = now or utcnow()
    sent = 0
    async with session_factory() as session:
        for household in await households(session):
            local = to_local(moment, household.timezone)
            if local.day > CATCH_UP_DAYS:
                continue
            period = MonthPeriod.from_date(local.date()).previous()
            outcome = await send_report(
                bot, session, household=household, period=period, settings=settings
            )
            if outcome is Delivery.SENT:
                sent += 1
            await session.commit()
    return sent


def build_scheduler(
    bot: Bot,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=ZoneInfo(settings.default_timezone))
    scheduler.add_job(
        run_monthly,
        trigger="cron",
        day=1,
        hour=REPORT_HOUR,
        minute=0,
        args=[bot, session_factory, settings],
        kwargs={"now": None},
        id="monthly-report",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    from finance_bot.jobs.bills import REMINDER_HOUR, run_bill_reminders
    from finance_bot.jobs.nudge import NUDGE_HOUR, run_nudges
    from finance_bot.jobs.weekly import WEEKLY_HOUR, WEEKLY_WEEKDAY, run_weekly
    from finance_bot.jobs.yearly import CATCH_UP_DAYS as YEAR_CATCH_UP
    from finance_bot.jobs.yearly import YEARLY_HOUR, run_yearly

    scheduler.add_job(
        run_bill_reminders,
        trigger="cron",
        hour=REMINDER_HOUR,
        minute=0,
        args=[bot, session_factory, settings],
        kwargs={"now": None},
        id="bill-reminders",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        run_weekly,
        trigger="cron",
        day_of_week=WEEKLY_WEEKDAY,
        hour=WEEKLY_HOUR,
        minute=0,
        args=[bot, session_factory, settings],
        kwargs={"now": None},
        id="weekly-summary",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        run_nudges,
        trigger="cron",
        hour=NUDGE_HOUR,
        minute=0,
        args=[bot, session_factory, settings],
        kwargs={"now": None},
        id="daily-nudge",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        run_yearly,
        trigger="cron",
        month=1,
        day=1,
        hour=YEARLY_HOUR,
        minute=0,
        args=[bot, session_factory, settings],
        kwargs={"now": None},
        id="yearly-review",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=YEAR_CATCH_UP * 24 * 3600,
    )
    return scheduler
