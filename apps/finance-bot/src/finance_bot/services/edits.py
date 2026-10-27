"""Edits, attribution and undo.

Any member may correct any transaction in the household — a shared ledger is only useful if the
person who notices the mistake can fix it. What keeps that honest is the record, not a permission
check: every change writes a ``transaction_edits`` row with the before/after snapshot, and the
original author is told who changed what.

Notification is best-effort: a blocked bot by the other member must never prevent the correction.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.services import ledger
from hb_core import (
    AmountParseError,
    format_amount,
    human_date,
    parse_amount,
    parse_datetime,
    to_local,
)
from hb_db.models import Household, Transaction, TransactionEdit, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.categories import resolve
from hb_db.repositories.views import TransactionView

logger = logging.getLogger(__name__)

EDITABLE_FIELDS = ("amount", "date", "merchant", "category")

FIELD_LABELS = {
    "amount": "nominal",
    "date": "tanggal",
    "merchant": "toko",
    "category": "kategori",
}


class EditError(Exception):
    """Something the user can fix, with a message meant for them."""


@dataclass(slots=True)
class EditOutcome:
    before: TransactionView
    view: TransactionView
    edit: TransactionEdit
    notified: bool
    is_foreign: bool


def parse_field_value(field: str, raw: str, *, currency: str = "IDR") -> Any:
    """Turn what the user typed into the value the repository expects."""
    text = raw.strip()
    if field == "amount":
        try:
            amount = parse_amount(text, currency=currency)
        except AmountParseError as exc:
            raise EditError(
                "Nominalnya belum bisa kubaca. Contoh: <i>45rb</i> atau <i>45.000</i>"
            ) from exc
        if amount <= 0:
            raise EditError("Nominal harus lebih dari nol.")
        return amount
    if field == "date":
        try:
            return parse_datetime(text)
        except ValueError as exc:
            raise EditError(
                "Tanggalnya belum bisa kubaca. Contoh: <i>12/10</i> atau <i>2026-10-12</i>"
            ) from exc
    if field == "merchant":
        normalised = " ".join(text.split())
        if not normalised:
            raise EditError("Nama tokonya kosong. Ketik namanya, atau /cancel.")
        return normalised[:120]
    raise EditError(f"Field {field!r} tidak dikenal dan tidak bisa diubah di sini.")


async def edit_transaction_field(
    session: AsyncSession,
    *,
    transaction: Transaction,
    editor: User,
    household: Household,
    field: str,
    raw_value: str,
    bot: Bot | None = None,
) -> EditOutcome:
    if field not in EDITABLE_FIELDS:
        raise EditError(f"Field {field!r} tidak dikenal.")

    view_before = await transactions_repo.to_view(session, transaction)

    if field == "category":
        category = await resolve(session, household.id, raw_value.strip().lower())
        edit = await transactions_repo.update_transaction(
            session, transaction, editor=editor, category_id=category.id
        )
    else:
        value = parse_field_value(field, raw_value, currency=transaction.currency)
        column = {"amount": "amount_minor", "date": "occurred_at", "merchant": "merchant"}[field]
        edit = await transactions_repo.update_transaction(
            session, transaction, editor=editor, **{column: value}
        )

    if edit is None:
        raise EditError("Nggak ada yang berubah — nilainya sudah sama.")

    view_after = await transactions_repo.to_view(session, transaction)
    is_foreign = transaction.created_by != editor.id
    notified = False
    if is_foreign and bot is not None:
        notified = await notify_author(
            bot,
            session,
            edit=edit,
            before=view_before,
            after=view_after,
            household=household,
            editor=editor,
        )
    return EditOutcome(
        before=view_before,
        view=view_after,
        edit=edit,
        notified=notified,
        is_foreign=is_foreign,
    )


def change_summary(before: TransactionView, after: TransactionView, field: str) -> str:
    if field == "amount":
        return (
            f"{format_amount(before.amount_minor, before.currency)} → "
            f"{format_amount(after.amount_minor, after.currency)}"
        )
    if field == "date":
        return f"{human_date(before.occurred_at)} → {human_date(after.occurred_at)}"
    if field == "merchant":
        return f"{before.merchant or '—'} → {after.merchant or '—'}"
    return f"{before.category_name} → {after.category_name}"


def notification_text(
    *,
    before: TransactionView,
    after: TransactionView,
    editor: User,
    household: Household,
    field: str,
) -> str:
    who = f"@{editor.username}" if editor.username else editor.display_name
    local_day = human_date(to_local(after.occurred_at, household.timezone))
    return (
        "✏️ <b>Catatanmu diubah</b>\n\n"
        f"{after.category_icon} {after.merchant or after.category_name}"
        f" · {format_amount(before.amount_minor, before.currency)} · {local_day}\n"
        f"Diubah oleh <b>{who}</b>: {FIELD_LABELS.get(field, field)} "
        f"{change_summary(before, after, field)}\n\n"
        f"Rumah: {household.name}. Semua anggota memang bisa mengoreksi catatan bersama."
    )


async def notify_author(
    bot: Bot,
    session: AsyncSession,
    *,
    edit: TransactionEdit,
    before: TransactionView,
    after: TransactionView,
    household: Household,
    editor: User,
) -> bool:
    author = await session.get(User, edit.original_author_id) if edit.original_author_id else None
    if author is None or author.id == editor.id:
        return False

    field = _field_of(before, after)
    text = notification_text(
        before=before, after=after, editor=editor, household=household, field=field
    )
    try:
        await bot.send_message(author.telegram_id, text)
        return True
    except TelegramAPIError:
        logger.warning(
            "could not notify user %s about edit %s", author.telegram_id, edit.id, exc_info=True
        )
        return False


def _field_of(before: TransactionView, after: TransactionView) -> str:
    if before.amount_minor != after.amount_minor:
        return "amount"
    if before.occurred_at != after.occurred_at:
        return "date"
    if before.merchant != after.merchant:
        return "merchant"
    return "category"


async def undo_last(
    session: AsyncSession, *, user: User, household: Household
) -> TransactionView | None:
    """Void the member's own most recent transaction."""
    transaction = await transactions_repo.latest_for_member(session, household.id, user.id)
    if transaction is None:
        return None
    await transactions_repo.void_transaction(
        session, transaction, editor=user, reason="undo dari chat"
    )
    return await transactions_repo.to_view(session, transaction)


async def recent_edits(
    session: AsyncSession, household_id: Any, *, limit: int = 5
) -> list[tuple[TransactionView, TransactionEdit, User | None]]:
    rows = await transactions_repo.recent_edits_for_household(session, household_id, limit=limit)
    results: list[tuple[TransactionView, TransactionEdit, User | None]] = []
    for edit, transaction in rows:
        editor = await session.get(User, edit.edited_by) if edit.edited_by else None
        results.append((await transactions_repo.to_view(session, transaction), edit, editor))
    return results


# --------------------------------------------------------------------------- draft edits


async def apply_draft_field(
    session: AsyncSession,
    *,
    draft: Any,
    household: Household,
    field: str,
    raw_value: str,
) -> str:
    """Edit a pending draft in place and return the human label of what changed."""
    payload = ledger.payload_of(draft)
    extracted = payload.extracted

    if field == "amount":
        value = parse_field_value("amount", raw_value, currency=extracted.currency)
        updated = extracted.model_copy(update={"amount": value, "confidence": 0.95})
        label: str = format_amount(value, extracted.currency)
    elif field == "date":
        value = parse_field_value("date", raw_value)
        updated = extracted.model_copy(update={"occurred_at": value, "confidence": 0.95})
        label = human_date(to_local(value, household.timezone))
    elif field == "merchant":
        value = parse_field_value("merchant", raw_value)
        updated = extracted.model_copy(update={"merchant": value, "confidence": 0.95})
        label = str(value)
    elif field == "category":
        category = await resolve(session, household.id, raw_value.strip().lower())
        updated = extracted.model_copy(update={"category_slug": category.slug, "confidence": 0.95})
        label = f"{category.icon} {category.name}"
    else:
        raise EditError(f"Field {field!r} tidak bisa diubah.")

    # A human confirmed the number, so the item-sum warning no longer applies.
    updated = updated.model_copy(update={"items": [] if field == "amount" else updated.items})
    payload = payload.model_copy(update={"extracted": updated})
    await drafts_repo.update_draft_payload(
        session, draft, payload.model_dump(mode="json"), updated.confidence
    )
    return label
