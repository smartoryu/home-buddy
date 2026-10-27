"""Budgets, accounts, categories and the quick stats command."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.services import finance
from hb_core import MonthPeriod
from hb_db.models import Household, User

router = Router(name="finance")

BUDGET_HELP = (
    "<b>🎯 Anggaran</b>\n\n"
    "Lihat: <code>/anggaran</code>\n"
    "Atur: <code>/anggaran makan 1,5jt</code>\n"
    "Hapus: <code>/anggaran hapus makan</code>\n\n"
    "Kategori yang tersedia ada di /kategori."
)


@router.message(Command("anggaran", "budget"))
async def budget(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    household: Household | None,
) -> None:
    if household is None:
        await message.answer("Ketik /start dulu ya.")
        return

    period = MonthPeriod.current(household.timezone)
    args = (command.args or "").strip()
    parts = args.split()

    if not parts:
        budgets = await finance.list_budgets(session, household, period)
        await message.answer(finance.render_budgets(budgets, period, household.currency))
        return

    action = parts[0].lower()
    try:
        if action in {"hapus", "delete", "reset"} and len(parts) >= 2:
            label = await finance.clear_budget(
                session, household=household, category_slug=parts[1], period=period
            )
            await message.answer(f"🗑️ Anggaran {label} untuk {period.label} dihapus.")
            return

        if action in {"set", "atur"} and len(parts) >= 3:
            label, limit = await finance.set_budget(
                session,
                household=household,
                category_slug=parts[1],
                raw_amount=" ".join(parts[2:]),
                period=period,
            )
        elif len(parts) >= 2:
            label, limit = await finance.set_budget(
                session,
                household=household,
                category_slug=parts[0],
                raw_amount=" ".join(parts[1:]),
                period=period,
            )
        else:
            await message.answer(BUDGET_HELP)
            return
    except finance.FinanceError as exc:
        await message.answer(f"⚠️ {exc}")
        return

    from hb_core import format_amount

    await message.answer(
        f"✅ Anggaran {label} untuk {period.label}: "
        f"<b>{format_amount(limit, household.currency)}</b>"
    )


@router.message(Command("akun", "accounts"))
async def accounts(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    if user is None or household is None:
        await message.answer("Ketik /start dulu ya.")
        return

    parts = (command.args or "").strip().split()
    try:
        if parts and parts[0].lower() == "tambah":
            name = parts[1] if len(parts) > 1 else ""
            kind = parts[2] if len(parts) > 2 else "cash"
            account = await finance.add_account(session, household=household, name=name, kind=kind)
            await message.answer(
                f"✅ Akun <b>{account.name}</b> ditambahkan. "
                f"Pakai dengan <code>/akun pakai {account.name}</code>."
            )
            return
        if parts and parts[0].lower() == "pakai":
            account = await finance.use_account(
                session, user=user, household=household, name=" ".join(parts[1:])
            )
            await message.answer(f"✅ Akun default kamu sekarang <b>{account.name}</b>.")
            return
        if parts and parts[0].lower() == "arsip":
            account = await finance.archive_account(
                session, household=household, name=" ".join(parts[1:])
            )
            await message.answer(f"📦 Akun <b>{account.name}</b> diarsipkan.")
            return
    except finance.FinanceError as exc:
        await message.answer(f"⚠️ {exc}")
        return

    rows = await finance.list_accounts(session, household)
    await message.answer(finance.render_accounts(rows, user))


@router.message(Command("kategori", "categories"))
async def categories(message: Message, session: AsyncSession, household: Household | None) -> None:
    if household is None:
        await message.answer("Ketik /start dulu ya.")
        return
    period = MonthPeriod.current(household.timezone)
    rows = await finance.category_overview(session, household, period)
    await message.answer(finance.render_categories(rows, period, household.currency))


@router.message(Command("stats", "ringkasan"))
async def stats(message: Message, session: AsyncSession, household: Household | None) -> None:
    if household is None:
        await message.answer("Ketik /start dulu ya.")
        return
    period = MonthPeriod.current(household.timezone)
    data = await finance.stats(session, household)
    await message.answer(finance.render_stats(data, household, period))


@router.callback_query(F.data == "budget:show")
async def budget_callback(
    callback: CallbackQuery, session: AsyncSession, household: Household | None
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    period = MonthPeriod.current(household.timezone)
    budgets = await finance.list_budgets(session, household, period)
    await callback.message.answer(finance.render_budgets(budgets, period, household.currency))
