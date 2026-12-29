"""Recurring bills: /tagihan commands and the Sudah dibayar / Nominal lain buttons."""

from __future__ import annotations

from datetime import date
from typing import Any, cast
from uuid import UUID

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.replies import reply_kwargs
from finance_bot.services import bills as bill_service
from hb_core import find_amount, format_amount, guess_category, human_date, to_local, utcnow
from hb_db.models import Household, RecurringBill, User
from hb_db.repositories import bills as bills_repo
from hb_db.repositories.categories import resolve

router = Router(name="bills")

BILL_HELP = (
    "<b>🧾 Tagihan tetap</b>\n\n"
    "Lihat: <code>/tagihan</code>\n"
    "Tambah: <code>/tagihan tambah listrik 450rb tgl 20</code>\n"
    "Hapus: <code>/tagihan hapus listrik</code>\n\n"
    "Pengingat dikirim H-1 dan saat jatuh tempo (08:00), dengan tombol "
    "<b>Sudah dibayar</b> dan <b>Nominal lain</b>."
)


class BillAmount(StatesGroup):
    #: A reminder's "Nominal lain" button was tapped: waiting for the real amount.
    waiting = State()


def _parse_callback(data: str | None) -> tuple[UUID, date] | None:
    parts = (data or "").split(":")
    if len(parts) != 4 or parts[0] != "bill" or parts[1] not in {"pay", "other"}:
        return None
    try:
        bill_id = UUID(hex=parts[2])
    except ValueError:
        return None
    due = bill_service.due_from_callback(parts[3])
    if due is None:
        return None
    return bill_id, due


async def _load_bill(
    session: AsyncSession, household_id: UUID, bill_id: UUID
) -> RecurringBill | None:
    bill = await bills_repo.get_bill(session, bill_id)
    if bill is None or bill.household_id != household_id:
        return None
    return bill


def _today(household: Household) -> date:
    local = to_local(utcnow(), household.timezone)
    return date(local.year, local.month, local.day)


@router.message(Command("tagihan", "bills"))
async def bills_command(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    reply = reply_kwargs(message)
    if household is None:
        await message.answer("Ketik /start dulu ya.", **reply)
        return
    args = (command.args or "").strip()
    head, _, rest = args.partition(" ")
    action = head.lower()
    rest = rest.strip()

    if not action or action in {"daftar", "list"}:
        await _list_bills(message, session, household, reply)
        return

    if action in {"tambah", "add", "baru"}:
        try:
            parsed = bill_service.parse_bill_add(rest, currency=household.currency)
        except bill_service.BillError as exc:
            await message.answer(f"⚠️ {exc}", **reply)
            return
        category = guess_category(parsed.name)
        category_row = await resolve(session, household.id, category.slug)
        try:
            bill = await bills_repo.create_bill(
                session,
                household_id=household.id,
                name=parsed.name,
                amount_minor=parsed.amount_minor,
                category_id=category_row.id,
                day_of_month=parsed.day_of_month,
                created_by=user.id if user is not None else None,
            )
        except bills_repo.BillError as exc:
            await message.answer(f"⚠️ {exc}", **reply)
            return
        await message.answer(
            f"✅ Tagihan <b>{bill.name}</b> {format_amount(bill.amount_minor, household.currency)}"
            f" tiap tanggal {bill.day_of_month} ditambahkan.\n\n"
            "Pengingat dikirim H-1 dan saat jatuh tempo pukul 08:00.",
            **reply,
        )
        return

    if action in {"hapus", "delete", "remove"}:
        if not rest:
            await message.answer("Format: <code>/tagihan hapus listrik</code>", **reply)
            return
        bill = await bills_repo.find_bill_by_name(session, household.id, rest)
        if bill is None:
            await message.answer(f"Tagihan <b>{rest}</b> tidak ditemukan. Lihat /tagihan.", **reply)
            return
        name = bill.name
        await bills_repo.delete_bill(session, bill)
        await message.answer(f"🗑️ Tagihan <b>{name}</b> dihapus.", **reply)
        return

    await message.answer(BILL_HELP, **reply)


async def _list_bills(
    message: Message, session: AsyncSession, household: Household, reply: dict[str, object]
) -> None:
    rows = await bills_repo.list_bills(session, household.id)
    if not rows:
        await message.answer(
            "Belum ada tagihan tetap.\n\nTambah: <code>/tagihan tambah listrik 450rb tgl 20</code>",
            **reply,  # type: ignore[arg-type]
        )
        return
    today = _today(household)
    lines = ["<b>🧾 Tagihan tetap</b>", ""]
    for bill in rows:
        due = bill_service.upcoming_due(bill, today)
        paid = await bill_service.is_paid(session, household, bill, due)
        lines.append(bill_service.listing_line(bill, due, paid=paid, currency=household.currency))
    lines += [
        "",
        "Tambah: <code>/tagihan tambah listrik 450rb tgl 20</code>",
        "Hapus: <code>/tagihan hapus listrik</code>",
    ]
    await message.answer("\n".join(lines), **reply)  # type: ignore[arg-type]


@router.callback_query(F.data.startswith("bill:pay:"))
async def bill_pay(
    callback: CallbackQuery,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    await callback.answer()
    message = cast(Any, callback.message)
    if user is None or household is None or message is None or not hasattr(message, "edit_text"):
        return
    parsed = _parse_callback(callback.data)
    if parsed is None:
        return
    bill_id, due = parsed
    bill = await _load_bill(session, household.id, bill_id)
    if bill is None:
        await message.edit_text("Tagihan ini sudah tidak ada.")
        return
    try:
        view = await bill_service.record_payment(
            session, bill=bill, user=user, household=household, due=due
        )
    except bill_service.BillError as exc:
        await message.edit_text(f"ℹ️ {exc}")
        return
    day = human_date(to_local(view.occurred_at, household.timezone))
    await message.edit_text(
        f"✅ <b>{bill.name}</b> dicatat {format_amount(view.amount_minor, view.currency)}"
        f" ({day}) oleh {user.display_name}."
    )


@router.callback_query(F.data.startswith("bill:other:"))
async def bill_other(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    await callback.answer()
    message = cast(Any, callback.message)
    if user is None or household is None or message is None or not hasattr(message, "edit_text"):
        return
    parsed = _parse_callback(callback.data)
    if parsed is None:
        return
    bill_id, due = parsed
    bill = await _load_bill(session, household.id, bill_id)
    if bill is None:
        await message.edit_text("Tagihan ini sudah tidak ada.")
        return
    await state.set_state(BillAmount.waiting)
    await state.update_data(bill_id=str(bill.id), due=due.isoformat())
    await message.answer(
        f"✏️ Berapa nominal <b>{bill.name}</b> bulan ini? "
        "Balas dengan angka, contoh: <code>450rb</code>.\nKetik /cancel untuk batal.",
        **reply_kwargs(message),
    )


@router.message(BillAmount.waiting, F.text & ~F.text.startswith("/"))
async def bill_amount(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    reply = reply_kwargs(message)
    if user is None or household is None:
        await state.clear()
        return
    data = await state.get_data()
    bill: RecurringBill | None = None
    due: date | None = None
    try:
        due = date.fromisoformat(str(data.get("due")))
        bill = await bills_repo.get_bill(session, UUID(str(data.get("bill_id"))))
    except (ValueError, TypeError):
        bill = None
    if bill is None or due is None or bill.household_id != household.id:
        await state.clear()
        await message.answer("Tagihannya sudah tidak ada.", **reply)
        return
    amount = find_amount(message.text or "", currency=household.currency)
    if amount is None or amount <= 0:
        await message.answer(
            "Nominalnya belum kebaca. Contoh: <code>450rb</code>, atau /cancel untuk batal.",
            **reply,
        )
        return
    await state.clear()
    try:
        view = await bill_service.record_payment(
            session, bill=bill, user=user, household=household, due=due, amount_minor=amount
        )
    except bill_service.BillError as exc:
        await message.answer(f"ℹ️ {exc}", **reply)
        return
    day = human_date(to_local(view.occurred_at, household.timezone))
    await message.answer(
        f"✅ <b>{bill.name}</b> dicatat {format_amount(view.amount_minor, view.currency)}"
        f" ({day}) oleh {user.display_name}.",
        **reply,
    )
