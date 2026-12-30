"""Correct a saved entry by replying to the bot's message for it.

A reply to the bot counts as addressing it, so no ``catat`` is needed in a group. The reply is
looked up through ``drafts.transaction_id``: the saved message id in ``drafts`` points at the
transaction(s) it became. One transaction → apply the correction; a saved batch → ask which line
first (``2 50rb``).

Every edit goes through :mod:`finance_bot.services.edits`, so it is attributed and recorded in
``transaction_edits`` exactly like the Ubah button.
"""

from __future__ import annotations

import re
from uuid import UUID

from aiogram import F, Router
from aiogram.filters import Filter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.replies import reply_kwargs
from finance_bot.services import edits
from finance_bot.services.corrections import parse_correction
from hb_core import TransactionStatus, format_amount, human_date, to_local
from hb_db.models import Household, Transaction, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import transactions as transactions_repo

router = Router(name="corrections")

CORRECTION_HINT = (
    "Aku belum paham koreksinya 🙏\n"
    "Balas ke pesan ini dengan salah satu:\n"
    "• <i>54rb</i> atau <i>salah, 54rb</i> — ubah nominal\n"
    "• <i>kategori transport</i> — ubah kategori\n"
    "• <i>kemarin</i> atau <i>tgl 25</i> — ubah tanggal\n"
    "• <i>di indomaret</i> — ubah toko\n"
    "• <i>catatan: untuk arisan</i> — ubah catatan (<i>catatan -</i> untuk mengosongkan)\n"
    "• <i>akun bca</i> — pindah ke akun lain\n"
    "• <i>hapus</i> — batalkan catatannya"
)


class CorrectionPick(StatesGroup):
    #: A reply to a saved batch: waiting for "<nomor> <koreksi>".
    waiting = State()


class ReplyToSavedDraft(Filter):
    """True when the message replies to a bot message that a saved draft maps to a transaction."""

    async def __call__(self, message: Message, session: AsyncSession | None = None) -> bool:
        reply = message.reply_to_message
        if reply is None or session is None or message.chat is None:
            return False
        sender = getattr(reply, "from_user", None)
        if sender is not None and not getattr(sender, "is_bot", False):
            return False
        drafts = await drafts_repo.saved_drafts_by_message(
            session, chat_id=message.chat.id, message_id=reply.message_id
        )
        return bool(drafts)


async def _transactions_for_reply(
    session: AsyncSession, message: Message, household: Household
) -> list[Transaction]:
    reply = message.reply_to_message
    if reply is None or message.chat is None:
        return []
    drafts = await drafts_repo.saved_drafts_by_message(
        session, chat_id=message.chat.id, message_id=reply.message_id
    )
    found: list[Transaction] = []
    for draft in drafts:
        if draft.transaction_id is None:
            continue
        transaction = await transactions_repo.get_transaction(
            session, draft.transaction_id, household.id
        )
        if transaction is not None:
            found.append(transaction)
    return found


async def _apply(
    message: Message,
    session: AsyncSession,
    *,
    transaction: Transaction,
    text: str,
    user: User,
    household: Household,
    bot: object | None,
) -> None:
    reply = reply_kwargs(message)
    correction = parse_correction(text, currency=household.currency)
    if correction is None:
        await message.answer(CORRECTION_HINT, **reply)
        return

    if correction.field == "void":
        if transaction.status == TransactionStatus.VOID:
            await message.answer("Catatan ini sudah dihapus.", **reply)
            return
        await transactions_repo.void_transaction(
            session, transaction, editor=user, reason="koreksi dari chat"
        )
        view = await transactions_repo.to_view(session, transaction)
        await message.answer(
            "🗑️ Dihapus:\n"
            f"{view.category_icon} {format_amount(view.amount_minor, view.currency)}"
            f" · {view.merchant or view.category_name}\n\n"
            "Catatannya tetap tersimpan sebagai <i>void</i>, "
            "jadi laporannya tidak berubah tanpa jejak.",
            **reply,
        )
        return

    try:
        outcome = await edits.edit_transaction_field(
            session,
            transaction=transaction,
            editor=user,
            household=household,
            field=correction.field,
            raw_value=correction.raw,
            bot=bot,  # type: ignore[arg-type]
        )
    except edits.EditError as exc:
        await message.answer(f"⚠️ {exc}", **reply)
        return

    summary = edits.change_summary(outcome.before, outcome.view, correction.field)
    lines = [
        f"✅ Diperbarui: {edits.FIELD_LABELS.get(correction.field, correction.field)} {summary}"
    ]
    if outcome.is_foreign:
        lines.append(
            "Pemilik catatan sudah diberi tahu"
            if outcome.notified
            else "Pemilik catatan tidak bisa dihubungi, tapi perubahan tetap tercatat."
        )
    await message.answer("\n".join(lines), **reply)


@router.message(CorrectionPick.waiting, F.text & ~F.text.startswith("/"))
async def pick_line(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot_instance: object | None = None,
) -> None:
    """A reply to a saved batch: ``<nomor> <koreksi>``."""
    data = await state.get_data()
    ids: list[str] = list(data.get("correction_ids") or [])
    text = (message.text or "").strip()
    match = re.match(r"^(\d{1,2})\s+(.+)$", text)
    if household is None or user is None or not ids:
        await state.clear()
        return
    if match is None:
        await message.answer(
            "Balas dengan nomor lalu koreksinya, contoh: <code>2 50rb</code>",
            **reply_kwargs(message),
        )
        return
    index = int(match.group(1)) - 1
    if not 0 <= index < len(ids):
        await message.answer(
            f"Nomornya harus 1–{len(ids)}. Contoh: <code>1 50rb</code>", **reply_kwargs(message)
        )
        return
    await state.clear()
    transaction = await transactions_repo.get_transaction(session, UUID(ids[index]), household.id)
    if transaction is None:
        await message.answer("Catatannya sudah tidak ada.", **reply_kwargs(message))
        return
    await _apply(
        message,
        session,
        transaction=transaction,
        text=match.group(2),
        user=user,
        household=household,
        bot=bot_instance,
    )


@router.message(ReplyToSavedDraft(), F.text & ~F.text.startswith("/"))
async def correct_by_reply(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot_instance: object | None = None,
) -> None:
    if user is None or household is None:
        return
    transactions = await _transactions_for_reply(session, message, household)
    if not transactions:
        return

    if len(transactions) > 1:
        views = [await transactions_repo.to_view(session, tx) for tx in transactions]
        rows = []
        for number, view in enumerate(views, start=1):
            day = human_date(to_local(view.occurred_at, household.timezone))
            rows.append(
                f"{number}. {view.category_icon} "
                f"{format_amount(view.amount_minor, view.currency)}"
                f" · {view.merchant or view.category_name} · {day}"
            )
        await state.set_state(CorrectionPick.waiting)
        await state.update_data(correction_ids=[str(view.id) for view in views])
        await message.answer(
            "Pesan itu berisi beberapa catatan. Yang mana yang mau dikoreksi?\n\n"
            + "\n".join(rows)
            + "\n\nBalas dengan nomor lalu koreksinya, contoh: <code>2 50rb</code>",
            **reply_kwargs(message),
        )
        return

    await _apply(
        message,
        session,
        transaction=transactions[0],
        text=message.text or "",
        user=user,
        household=household,
        bot=bot_instance,
    )
