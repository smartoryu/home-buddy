"""Editing: a pending draft, or an existing transaction — by any member, always attributed."""

from __future__ import annotations

import logging
from html import escape
from uuid import UUID

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.keyboards.draft import draft_keyboard, parse_draft_id
from finance_bot.keyboards.edit import (
    draft_edit_menu as draft_edit_keyboard,
)
from finance_bot.keyboards.edit import (
    history_item,
    transaction_accounts,
    transaction_categories,
    transaction_edit_menu,
)
from finance_bot.services import edits, ledger
from hb_core import format_amount, human_date, to_local
from hb_db.models import Draft, Household, Transaction, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import households as households_repo
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.views import TransactionView

logger = logging.getLogger(__name__)
router = Router(name="editing")


class DraftEdit(StatesGroup):
    waiting = State()


class TransactionEdit(StatesGroup):
    waiting = State()


PROMPTS = {
    "amount": "Nominal baru? Contoh: <i>54rb</i> atau <i>54.000</i>",
    "date": "Tanggal baru? Contoh: <i>12/10</i> atau <i>2026-10-12</i>",
    "merchant": "Nama tokonya? Ketik <i>-</i> untuk mengosongkan.",
    "note": "Catatan barunya? Ketik <i>-</i> untuk mengosongkan.",
}


def _hex_of(callback: CallbackQuery) -> str:
    return (callback.data or "").split(":")[2]


# --------------------------------------------------------------------------- drafts


@router.callback_query(F.data.startswith("d:edit:"))
async def draft_edit_menu(
    callback: CallbackQuery, session: AsyncSession, household: Household | None
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    draft = await _draft(session, _hex_of(callback), household)
    if draft is None:
        await callback.message.edit_text("Draf ini sudah tidak ada.")
        return
    await callback.message.edit_reply_markup(reply_markup=draft_edit_keyboard(draft.id.hex))


@router.callback_query(F.data.startswith("d:field:"))
async def draft_pick_field(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    household: Household | None,
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    _, _, raw, field = (callback.data or "").split(":", 3)
    draft = await _draft(session, raw, household)
    if draft is None:
        await callback.message.edit_text("Draf ini sudah tidak ada.")
        return

    await state.set_state(DraftEdit.waiting)
    await state.update_data(draft_hex=raw, field=field)
    await callback.message.edit_text(
        f"<b>Ubah {field}</b>\n\n{PROMPTS.get(field, 'Nilai baru?')}\n\n/cancel untuk batal.",
        reply_markup=None,
    )


@router.message(DraftEdit.waiting, F.text, ~F.text.startswith("/"))
async def draft_apply_field(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    data = await state.get_data()
    await state.clear()
    if user is None or household is None or not isinstance(message.text, str):
        return

    draft = await _draft_by_id(session, data.get("draft_hex", ""), household)
    if draft is None:
        await message.answer("Draf ini sudah tidak ada.")
        return

    field = str(data.get("field", ""))
    try:
        label = await edits.apply_draft_field(
            session, draft=draft, household=household, field=field, raw_value=message.text
        )
    except edits.EditError as exc:
        await message.answer(f"⚠️ {exc}")
        return

    payload = ledger.payload_of(draft)
    accounts = await ledger.account_options(session, household)
    await message.answer(
        f"✅ {field.capitalize()} diperbarui: <b>{label}</b>\n\n"
        + ledger.draft_text(payload, household=household)
        + "\n\n<i>Simpan, ubah, atau buang?</i>",
        reply_markup=draft_keyboard(
            draft,
            accounts=accounts,
            needs_review=False,  # a human just confirmed the value
            currency=household.currency,
        ),
    )


# --------------------------------------------------------------------------- transactions


@router.message(Command("riwayat"))
async def history(message: Message, session: AsyncSession, household: Household | None) -> None:
    if household is None:
        await message.answer("Ketik /start dulu ya.")
        return

    views = await transactions_repo.views_recent(session, household.id, limit=10)
    if not views:
        await message.answer("Belum ada transaksi. Kirim foto struk atau tulis <i>kopi 25rb</i>.")
        return

    from aiogram.types import InlineKeyboardMarkup

    groups = group_history(views, household.timezone)
    ordered = [view for _, categories in groups for _, items in categories for view in items]
    rows = [
        [
            history_item(
                view.id.hex,
                f"{view.category_icon} {format_amount(view.amount_minor, view.currency)}"
                f" · {view.merchant or view.category_name}",
            )
        ]
        for view in ordered  # same order as the text, so the buttons read top to bottom
    ]
    lines = ["<b>Transaksi terakhir</b>"]
    for day, categories in groups:
        lines += ["", f"<b>{day}</b>"]
        for label, items in categories:
            lines.append(label)
            lines += [f"  • {history_item_text(view)}" for view in items]
    lines += ["", "<i>Ketuk salah satu untuk mengoreksi. Semua anggota boleh mengoreksi.</i>"]
    await message.answer("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("t:edit:"))
async def transaction_menu(
    callback: CallbackQuery, session: AsyncSession, household: Household | None
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    transaction = await _transaction(session, _hex_of(callback), household)
    if transaction is None:
        await callback.message.edit_text("Transaksi ini sudah tidak ada.")
        return
    await callback.message.edit_reply_markup(reply_markup=transaction_edit_menu(transaction.id.hex))


@router.callback_query(F.data.startswith("t:cats:"))
async def transaction_categories_menu(
    callback: CallbackQuery, session: AsyncSession, household: Household | None
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    transaction = await _transaction(session, _hex_of(callback), household)
    if transaction is None:
        await callback.message.edit_text("Transaksi ini sudah tidak ada.")
        return
    view = await transactions_repo.to_view(session, transaction)
    await callback.message.edit_reply_markup(
        reply_markup=transaction_categories(transaction.id.hex, kind=view.category_kind)
    )


@router.callback_query(F.data.startswith("t:accs:"))
async def transaction_accounts_menu(
    callback: CallbackQuery, session: AsyncSession, household: Household | None
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    transaction = await _transaction(session, _hex_of(callback), household)
    if transaction is None:
        await callback.message.edit_text("Transaksi ini sudah tidak ada.")
        return
    accounts = [
        (account.id.hex, account.name)
        for account in await households_repo.list_accounts(session, household.id)
        if account.currency == transaction.currency
    ]
    await callback.message.edit_reply_markup(
        reply_markup=transaction_accounts(
            transaction.id.hex, accounts, current=transaction.account_id.hex
        )
    )


@router.callback_query(F.data.startswith("t:acc:"))
async def transaction_set_account(
    callback: CallbackQuery,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot: Bot,
) -> None:
    await callback.answer()
    if user is None or household is None or not isinstance(callback.message, Message):
        return
    _, _, raw, account_hex = (callback.data or "").split(":", 3)
    transaction = await _transaction(session, raw, household)
    if transaction is None:
        await callback.message.edit_text("Transaksi ini sudah tidak ada.")
        return
    try:
        matches = [
            account
            for account in await households_repo.list_accounts(session, household.id)
            if account.id.hex.startswith(account_hex)
        ]
        if len(matches) != 1:
            raise edits.EditError("Akun itu sudah tidak ada.")
        account = matches[0]
        outcome = await edits.edit_transaction_field(
            session,
            transaction=transaction,
            editor=user,
            household=household,
            field="account",
            raw_value=account.name,
            bot=bot,
        )
    except (edits.EditError, ValueError) as exc:
        await callback.message.edit_text(f"⚠️ {exc}")
        return
    await callback.message.edit_text(_outcome_text(outcome, field="account", household=household))


@router.callback_query(F.data.startswith("t:cat:"))
async def transaction_set_category(
    callback: CallbackQuery,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot: Bot,
) -> None:
    await callback.answer()
    if user is None or household is None or not isinstance(callback.message, Message):
        return
    _, _, raw, slug = (callback.data or "").split(":", 3)
    transaction = await _transaction(session, raw, household)
    if transaction is None:
        await callback.message.edit_text("Transaksi ini sudah tidak ada.")
        return

    try:
        outcome = await edits.edit_transaction_field(
            session,
            transaction=transaction,
            editor=user,
            household=household,
            field="category",
            raw_value=slug,
            bot=bot,
        )
    except edits.EditError as exc:
        await callback.message.edit_text(f"⚠️ {exc}")
        return

    await callback.message.edit_text(_outcome_text(outcome, field="category", household=household))


@router.callback_query(F.data.startswith("t:field:"))
async def transaction_pick_field(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    household: Household | None,
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    _, _, raw, field = (callback.data or "").split(":", 3)
    transaction = await _transaction(session, raw, household)
    if transaction is None:
        await callback.message.edit_text("Transaksi ini sudah tidak ada.")
        return

    await state.set_state(TransactionEdit.waiting)
    await state.update_data(tx_hex=raw, field=field)
    await callback.message.edit_text(
        f"<b>Ubah {field}</b>\n\n{PROMPTS.get(field, 'Nilai baru?')}\n\n/cancel untuk batal."
    )


@router.message(TransactionEdit.waiting, F.text, ~F.text.startswith("/"))
async def transaction_apply_field(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot: Bot,
) -> None:
    data = await state.get_data()
    await state.clear()
    if user is None or household is None or not isinstance(message.text, str):
        return

    transaction = await _transaction(session, data.get("tx_hex", ""), household)
    if transaction is None:
        await message.answer("Transaksi ini sudah tidak ada.")
        return

    field = str(data.get("field", ""))
    try:
        outcome = await edits.edit_transaction_field(
            session,
            transaction=transaction,
            editor=user,
            household=household,
            field=field,
            raw_value=message.text,
            bot=bot,
        )
    except edits.EditError as exc:
        await message.answer(f"⚠️ {exc}")
        return

    await message.answer(_outcome_text(outcome, field=field, household=household))


@router.message(Command("undo"))
async def undo(
    message: Message, session: AsyncSession, user: User | None, household: Household | None
) -> None:
    if user is None or household is None:
        await message.answer("Ketik /start dulu ya.")
        return
    view = await edits.undo_last(session, user=user, household=household)
    if view is None:
        await message.answer("Belum ada transaksi milikmu yang bisa dibatalkan.")
        return
    await message.answer(
        "↩️ Dibatalkan:\n"
        f"{view.category_icon} {format_amount(view.amount_minor, view.currency)}"
        f" · {view.merchant or view.category_name}\n\n"
        "Catatannya tetap tersimpan sebagai <i>void</i>, jadi laporan bulan lalu tidak berubah "
        "tanpa jejak."
    )


@router.message(Command("history"))
async def edit_history(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    household: Household | None,
) -> None:
    """Recent corrections in this household — who changed what, newest first."""
    if household is None:
        await message.answer("Ketik /start dulu ya.")
        return
    _ = command
    rows = await edits.recent_edits(session, household.id)
    if not rows:
        await message.answer("Belum ada koreksi. Semua catatan masih seperti saat dibuat.")
        return

    lines = ["<b>Koreksi terakhir</b>", ""]
    for view, edit, editor in rows:
        who = (
            f"@{editor.username}"
            if editor and editor.username
            else (editor.display_name if editor else "?")
        )
        before = format_amount(int(edit.before.get("amount_minor", 0)), view.currency)
        after = format_amount(int(edit.after.get("amount_minor", 0)), view.currency)
        when = human_date(to_local(edit.edited_at, household.timezone))
        detail = f"{before} → {after}" if before != after else "detail lain"
        lines.append(f"• {when} · {view.merchant or view.category_name} · {who}: {detail}")
    await message.answer("\n".join(lines))


# --------------------------------------------------------------------------- helpers


def group_history(
    views: list[TransactionView], tz_name: str
) -> list[tuple[str, list[tuple[str, list[TransactionView]]]]]:
    """Newest day first; inside a day, categories in order of their newest entry.

    Returns ``[(day label, [(category label, [entries newest first])])]``. Every entry stays in
    exactly one group, so nothing is lost by grouping.
    """
    days: dict[object, dict[str, list[TransactionView]]] = {}
    for view in sorted(views, key=lambda item: item.occurred_at, reverse=True):
        day = to_local(view.occurred_at, tz_name).date()
        label = f"{view.category_icon} {escape(view.category_name)}"
        days.setdefault(day, {}).setdefault(label, []).append(view)
    return [
        (human_date(to_local(items[0].occurred_at, tz_name)), list(categories.items()))
        for _, categories in days.items()
        for items in [next(iter(categories.values()))]
    ]


def history_item_text(view: TransactionView) -> str:
    """``Rp 45.000 · untuk arisan``: the amount and its note (the store when there is no note)."""
    detail = view.note or view.merchant
    amount = format_amount(view.amount_minor, view.currency)
    return f"{amount} · {edits.clip_note(detail)}" if detail else amount


def _outcome_text(outcome: edits.EditOutcome, *, field: str, household: Household) -> str:
    summary = edits.change_summary(outcome.before, outcome.view, field)
    lines = [f"✅ Diperbarui: {edits.FIELD_LABELS.get(field, field)} {summary}"]
    if outcome.is_foreign:
        lines.append(
            "Pemilik catatan sudah diberi tahu"
            if outcome.notified
            else "Pemilik catatan tidak bisa dihubungi, tapi perubahan tetap tercatat."
        )
    return "\n".join(lines)


async def _draft(session: AsyncSession, raw: str, household: Household) -> Draft | None:
    return await _draft_by_id(session, raw, household)


async def _draft_by_id(session: AsyncSession, raw: str, household: Household) -> Draft | None:
    try:
        draft_id = UUID(hex=parse_draft_id(raw))
    except (ValueError, TypeError):
        return None
    draft = await drafts_repo.get_draft(session, draft_id)
    if draft is None or draft.household_id != household.id:
        return None
    return draft


async def _transaction(session: AsyncSession, raw: str, household: Household) -> Transaction | None:
    try:
        tx_id = UUID(hex=parse_draft_id(raw))
    except (ValueError, TypeError):
        return None
    return await transactions_repo.get_transaction(session, tx_id, household.id)
