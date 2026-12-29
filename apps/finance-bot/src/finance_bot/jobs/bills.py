"""Daily bill reminders at 08:00 (household timezone).

For every active bill due tomorrow (H-1) or today, and not yet paid this month, one message goes
to the linked group (or the owner privately): "Listrik ±Rp 450.000 jatuh tempo besok" with
Sudah dibayar / Nominal lain buttons. Each reminder claims ``bill:<id>:<due>:<offset>`` in
``report_deliveries`` first, so a restart or a second run never sends it twice.
"""

from __future__ import annotations

import logging
from datetime import date, datetime

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finance_bot.config import Settings
from finance_bot.jobs.common import Delivery, households, target_chat
from finance_bot.keyboards.bills import reminder_keyboard
from finance_bot.services import bills as bill_service
from hb_core import to_local, utcnow
from hb_db.models import Household, RecurringBill
from hb_db.repositories import bills as bills_repo
from hb_db.repositories import drafts as drafts_repo

logger = logging.getLogger(__name__)

#: 08:00 household time.
REMINDER_HOUR = 8


async def send_reminder(
    bot: Bot,
    session: AsyncSession,
    *,
    household: Household,
    bill: RecurringBill,
    due: date,
    offset: str,
) -> Delivery:
    key = f"bill:{bill.id}:{due.isoformat()}:{offset}"
    if not await drafts_repo.claim_delivery(session, household_id=household.id, period=key):
        return Delivery.SKIPPED
    if await bill_service.is_paid(session, household, bill, due):
        await drafts_repo.release_delivery(session, household_id=household.id, period=key)
        return Delivery.SKIPPED
    target = await target_chat(session, household)
    if target is None:
        await drafts_repo.release_delivery(session, household_id=household.id, period=key)
        return Delivery.FAILED
    text = bill_service.reminder_text(bill, due, offset=offset, currency=household.currency)
    try:
        await bot.send_message(target, text, reply_markup=reminder_keyboard(bill.id, due))
    except TelegramAPIError:
        logger.warning("bill reminder failed for %s/%s", household.id, bill.name, exc_info=True)
        await drafts_repo.release_delivery(session, household_id=household.id, period=key)
        return Delivery.FAILED
    return Delivery.SENT


async def run_bill_reminders(
    bot: Bot,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    now: datetime | None = None,
) -> int:
    """Send every reminder due right now. Returns how many were sent."""
    moment = now or utcnow()
    sent = 0
    async with session_factory() as session:
        for household in await households(session):
            today = to_local(moment, household.timezone).date()
            for bill in await bills_repo.list_bills(session, household.id):
                due_months = [
                    (today.year, today.month),
                    bill_service.next_month(today.year, today.month),
                ]
                for year, month in due_months:
                    due = bill_service.due_date(bill, year, month)
                    delta = (due - today).days
                    offset = {1: "d-1", 0: "d0"}.get(delta)
                    if offset is None:
                        continue
                    outcome = await send_reminder(
                        bot, session, household=household, bill=bill, due=due, offset=offset
                    )
                    if outcome is Delivery.SENT:
                        sent += 1
                    await session.commit()
    return sent
