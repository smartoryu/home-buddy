"""/tahunan — the year-in-review on demand (/tahunan or /tahunan 2025)."""

from __future__ import annotations

from typing import Any, cast

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.config import Settings
from finance_bot.replies import is_group, reply_kwargs
from finance_bot.services import reporting
from finance_bot.services import yearly as yearly_service
from hb_core import YearPeriod, to_local, utcnow
from hb_db.models import Household

router = Router(name="yearly")


@router.message(Command("tahunan", "yearly"))
async def yearly_command(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    household: Household | None,
    settings: Settings,
    bot_instance: Any | None = None,
) -> None:
    reply = reply_kwargs(message)
    if household is None:
        await message.answer("Ketik /start dulu ya.", **reply)
        return
    args = (command.args or "").strip()
    today = to_local(utcnow(), household.timezone).date()
    if args:
        if not (len(args) == 4 and args.isdigit()):
            await message.answer("Format: <code>/tahunan 2025</code>", **reply)
            return
        if int(args) > today.year:
            await message.answer("Tahun itu belum lewat 🙂", **reply)
            return
        try:
            year = YearPeriod.parse(args)
        except ValueError:
            await message.answer("Format: <code>/tahunan 2025</code>", **reply)
            return
    else:
        year = YearPeriod(today.year - 1)

    data = await yearly_service.build_yearly(session, household, year)
    await message.answer(yearly_service.render_yearly(data), **reply)

    base_url = str(getattr(settings, "quickchart_url", "https://quickchart.io/chart"))
    image = await reporting.fetch_chart(yearly_service.chart_url(data, base_url))
    if image is not None and bot_instance is not None:
        photo_kwargs: dict[str, Any] = {}
        if is_group(message):
            photo_kwargs = {
                "reply_to_message_id": message.message_id,
                "allow_sending_without_reply": True,
            }
        await cast(Any, bot_instance).send_photo(
            chat_id=message.chat.id,
            photo=BufferedInputFile(image, filename=f"tahunan-{year.key}.png"),
            caption=f"Pengeluaran per bulan {year.label}",
            **photo_kwargs,
        )
