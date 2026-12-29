"""/cari — search the ledger from the chat."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.keyboards.edit import history_item
from finance_bot.replies import reply_kwargs
from finance_bot.services import search as search_service
from hb_core import format_amount
from hb_db.models import Household

router = Router(name="search")

SEARCH_HELP = (
    "<b>🔍 Cari transaksi</b>\n\n"
    "• <code>/cari bensin</code> — teks di toko, catatan, atau kategori\n"
    "• <code>/cari &gt;500rb</code> atau <code>/cari &lt;50rb</code> — nominal\n"
    "• <code>/cari oktober makan</code> atau <code>/cari 2026-10</code> — bulan\n\n"
    "Bisa digabung: <code>/cari oktober &gt;100rb kopi</code>"
)


@router.message(Command("cari", "search"))
async def search_command(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    household: Household | None,
) -> None:
    reply = reply_kwargs(message)
    if household is None:
        await message.answer("Ketik /start dulu ya.", **reply)
        return
    args = (command.args or "").strip()
    if not args:
        await message.answer(SEARCH_HELP, **reply)
        return
    try:
        query = search_service.parse_search_query(args, currency=household.currency)
    except search_service.SearchError as exc:
        await message.answer(f"⚠️ {exc}", **reply)
        return
    if query.is_empty:
        await message.answer(SEARCH_HELP, **reply)
        return

    views, total_minor, count = await search_service.run_search(session, household, query)
    if count == 0:
        await message.answer(
            f"Tidak ada transaksi yang cocok dengan <code>{args}</code>.\n\n{SEARCH_HELP}",
            **reply,
        )
        return

    text = search_service.render_search(
        views,
        total_minor=total_minor,
        count=count,
        raw_query=args,
        household=household,
    )
    rows = [
        [
            history_item(
                view.id.hex,
                f"{view.category_icon} {view.merchant or view.category_name} · "
                f"{format_amount(view.amount_minor, view.currency)}",
            )
        ]
        for view in views
    ]
    await message.answer(
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        **reply,
    )
