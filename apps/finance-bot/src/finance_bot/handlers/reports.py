"""Reports and CSV exports."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.config import Settings
from finance_bot.services import reporting
from hb_core import MonthPeriod, human_date, utcnow
from hb_db.models import Household

router = Router(name="reports")


def _period(raw: str | None, household: Household) -> MonthPeriod:
    """``/laporan 2026-09`` or nothing (current month in the household timezone)."""
    if raw and raw.strip():
        return MonthPeriod.parse(raw.strip().split()[0])
    return MonthPeriod.current(household.timezone)


HELP = (
    "Format: <code>/laporan</code> untuk bulan ini, "
    "atau <code>/laporan 2026-09</code> untuk bulan tertentu."
)


@router.message(Command("laporan", "report"))
async def report(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    household: Household | None,
    settings: Settings,
    bot: Bot,
) -> None:
    if household is None:
        await message.answer("Ketik /start dulu ya.")
        return

    try:
        period = _period(command.args, household)
    except ValueError:
        await message.answer(HELP)
        return

    await reporting.deliver(
        bot,
        message.chat.id,
        household=household,
        period=period,
        session=session,
        settings=settings,
    )


@router.callback_query(F.data == "report:now")
async def report_now(
    callback: CallbackQuery,
    session: AsyncSession,
    household: Household | None,
    settings: Settings,
    bot: Bot,
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    period = MonthPeriod.current(household.timezone)
    await reporting.deliver(
        bot,
        callback.message.chat.id,
        household=household,
        period=period,
        session=session,
        settings=settings,
    )


@router.message(Command("export"))
async def export(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    household: Household | None,
    bot: Bot,
) -> None:
    if household is None:
        await message.answer("Ketik /start dulu ya.")
        return

    try:
        period = _period(command.args, household)
    except ValueError:
        await message.answer("Format: <code>/export</code> atau <code>/export 2026-09</code>.")
        return

    payload, filename, count = await reporting.export_bytes(session, household, period)
    if count == 0:
        await message.answer(f"Belum ada transaksi di {period.label} — tidak ada yang diekspor.")
        return

    await bot.send_document(
        message.chat.id,
        BufferedInputFile(payload, filename=filename),
        caption=(
            f"📄 {count} transaksi · {period.label}\n"
            f"Diekspor {human_date(utcnow(), household.timezone)}"
        ),
    )
