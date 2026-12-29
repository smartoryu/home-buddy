"""Ledger operations for the bot: drafts in, transactions out.

The AI layer produces an :class:`ExtractedTransaction`; this module turns it into a draft row,
renders it, and only writes to ``transactions`` when a human taps Save.
"""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import (
    DatedBatch,
    DraftPayload,
    DraftStatus,
    ExtractedTransaction,
    MonthPeriod,
    TransactionSource,
    format_amount,
    human_date,
    to_local,
    utcnow,
)
from hb_db.models import Account, Draft, Household, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import households as households_repo
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.categories import resolve
from hb_db.repositories.views import MonthSummary, TransactionView


class DraftError(Exception):
    """A draft the user can no longer act on, or an argument that does not fit it."""


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def create_batch_drafts(
    session: AsyncSession,
    *,
    user: User,
    household: Household,
    chat_id: int,
    batch: DatedBatch,
    source: TransactionSource = TransactionSource.TEXT,
) -> tuple[UUID, list[Draft]]:
    """One draft per line of a date-led message, sharing a batch id."""
    batch_id = uuid4()
    drafts: list[Draft] = []
    for entry in batch.entries:
        payload = DraftPayload(extracted=entry, source=source)
        draft = await drafts_repo.create_draft(
            session,
            household_id=household.id,
            user_id=user.id,
            chat_id=chat_id,
            payload=payload.model_dump(mode="json"),
            confidence=entry.confidence,
            batch_id=batch_id,
        )
        drafts.append(draft)
    return batch_id, drafts


async def pending_batch(
    session: AsyncSession, batch_id: UUID, *, household: Household
) -> list[Draft]:
    """The still-pending drafts of a batch, scoped to the household."""
    drafts = await drafts_repo.list_batch(session, batch_id)
    return [
        draft
        for draft in drafts
        if draft.household_id == household.id and draft.status is DraftStatus.PENDING
    ]


def batch_text(
    drafts: list[Draft],
    *,
    household: Household,
    skipped: tuple[str, ...] = (),
) -> str:
    """Render a whole batch as one message with one total."""
    if not drafts:
        return "Tidak ada catatan di pesan ini."

    payloads = [payload_of(draft) for draft in drafts]
    first = payloads[0].extracted
    day = human_date(to_local(first.occurred_at, household.timezone)) if first.occurred_at else "—"
    total = sum(payload.extracted.amount for payload in payloads)

    lines = [f"📅 <b>{day}</b> · {len(payloads)} catatan", ""]
    for payload in payloads:
        entry = payload.extracted
        sign = "+" if str(entry.kind) == "income" else "−"
        amount = format_amount(entry.amount, entry.currency or household.currency)
        label = entry.merchant or entry.category.name
        lines.append(f"{entry.category.icon} {sign}{amount} · {label}")
    lines += ["", f"<b>Total: {format_amount(total, household.currency)}</b>"]

    if skipped:
        lines += ["", f"<i>{len(skipped)} baris dilewati: " + ", ".join(skipped[:3]) + "</i>"]

    lines += [
        "",
        "<i>Simpan semuanya sekaligus? Semua tercatat di tanggal yang sama.</i>",
    ]
    return "\n".join(lines)


async def save_batch(
    session: AsyncSession,
    *,
    drafts: list[Draft],
    user: User,
    household: Household,
) -> tuple[list[TransactionView], list[str]]:
    """Save every draft in the batch; one failure does not roll back the others."""
    saved: list[TransactionView] = []
    problems: list[str] = []
    for draft in drafts:
        try:
            saved.append(await save_draft(session, draft=draft, user=user, household=household))
        except DraftError as exc:
            problems.append(f"{draft.id.hex[:6]}: {exc}")
    return saved, problems


async def discard_batch(session: AsyncSession, *, drafts: list[Draft], user: User) -> int:
    discarded = 0
    for draft in drafts:
        try:
            await discard_draft(session, draft=draft, user=user)
            discarded += 1
        except DraftError:
            continue
    return discarded


def batch_total(drafts: list[Draft]) -> int:
    return sum(payload_of(draft).extracted.amount for draft in drafts)


async def create_draft(
    session: AsyncSession,
    *,
    user: User,
    household: Household,
    chat_id: int,
    extracted: ExtractedTransaction,
    source: TransactionSource,
    telegram_file_id: str | None = None,
    sha256: str | None = None,
    extracted_by: str | None = None,
) -> Draft:
    payload = DraftPayload(
        extracted=extracted,
        source=source,
        telegram_file_id=telegram_file_id,
        sha256=sha256,
        extracted_by=extracted_by,
    )
    return await drafts_repo.create_draft(
        session,
        household_id=household.id,
        user_id=user.id,
        chat_id=chat_id,
        payload=payload.model_dump(mode="json"),
        confidence=extracted.confidence,
    )


def payload_of(draft: Draft) -> DraftPayload:
    return DraftPayload.model_validate(draft.payload)


async def duplicate_transaction(
    session: AsyncSession, *, household_id: Any, sha256: str
) -> TransactionView | None:
    """A receipt already recorded in this household, if the hash matches."""
    attachment = await transactions_repo.find_by_sha(session, sha256)
    if attachment is None or attachment.transaction_id is None:
        return None
    transaction = await transactions_repo.get_transaction(
        session, attachment.transaction_id, household_id
    )
    if transaction is None:
        return None
    return await transactions_repo.to_view(session, transaction)


async def account_options(session: AsyncSession, household: Household) -> list[Account]:
    accounts: list[Account] = await households_repo.list_accounts(session, household.id)
    return accounts


async def save_draft(
    session: AsyncSession,
    *,
    draft: Draft,
    user: User,
    household: Household,
    category_slug: str | None = None,
    account_index: int | None = None,
    amount_override: int | None = None,
    occurred_at_override: Any | None = None,
    merchant_override: str | None = None,
) -> TransactionView:
    """Write the draft to the ledger, once."""
    if draft.status is not DraftStatus.PENDING:
        raise DraftError("Draf ini sudah diproses.")
    if draft.user_id != user.id:
        raise DraftError("Draf ini bukan milikmu.")

    payload = payload_of(draft)
    extracted = payload.extracted
    if amount_override is not None:
        extracted = extracted.model_copy(update={"amount": amount_override})
    if occurred_at_override is not None:
        extracted = extracted.model_copy(update={"occurred_at": occurred_at_override})
    if merchant_override is not None:
        extracted = extracted.model_copy(update={"merchant": merchant_override})

    slug = category_slug or extracted.category_slug
    category = await resolve(session, household.id, slug, kind=extracted.kind)

    accounts = await account_options(session, household)
    if account_index is not None and 0 <= account_index < len(accounts):
        account = accounts[account_index]
    else:
        account = await households_repo.default_account(session, user)

    occurred_at = extracted.occurred_at or utcnow()

    transaction = await transactions_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=user.id,
        account_id=account.id,
        category_id=category.id,
        amount_minor=extracted.amount,
        currency=extracted.currency or household.currency,
        occurred_at=occurred_at,
        merchant=extracted.merchant,
        note=extracted.note,
        source=payload.source,
        items=extracted.items,
    )

    if payload.sha256 and payload.telegram_file_id:
        await transactions_repo.attach_receipt(
            session,
            transaction_id=transaction.id,
            telegram_file_id=payload.telegram_file_id,
            telegram_file_unique_id=None,
            sha256=payload.sha256,
        )

    # Remember which transaction this draft became: a reply to the saved message finds it.
    draft.transaction_id = transaction.id
    await drafts_repo.close_draft(session, draft, DraftStatus.SAVED)
    return await transactions_repo.to_view(session, transaction)


async def discard_draft(session: AsyncSession, *, draft: Draft, user: User) -> None:
    if draft.user_id != user.id:
        raise DraftError("Draf ini bukan milikmu.")
    await drafts_repo.close_draft(session, draft, DraftStatus.DISCARDED)


async def category_change(session: AsyncSession, *, draft: Draft, slug: str) -> str:
    """Rewrite the draft payload's category and return the human label."""
    payload = payload_of(draft)
    updated = payload.extracted.model_copy(update={"category_slug": slug})
    payload = payload.model_copy(update={"extracted": updated})
    await drafts_repo.update_draft_payload(
        session, draft, payload.model_dump(mode="json"), updated.confidence
    )
    category = await resolve(session, draft.household_id, slug)
    return f"{category.icon} {category.name}"


async def month_total(session: AsyncSession, household: Household) -> int:
    period = MonthPeriod.current(household.timezone)
    summary: MonthSummary = await transactions_repo.summary(
        session, household.id, period, tz_name=household.timezone
    )
    return int(summary.expense_minor)


# --------------------------------------------------------------------------- rendering


def draft_text(
    payload: DraftPayload, *, household: Household, category_label: str | None = None
) -> str:
    tx = payload.extracted
    amount = format_amount(tx.amount, tx.currency or household.currency)
    date = human_date(to_local(tx.occurred_at, household.timezone)) if tx.occurred_at else "—"
    kind = "Pemasukan" if str(tx.kind) == "income" else "Pengeluaran"

    lines = [f"<b>{amount}</b> · {kind}", ""]
    if tx.merchant:
        lines.append(f"🏪 {tx.merchant}")
    lines.append(f"🏷️ {category_label or tx.category.label}")
    lines.append(f"📅 {date}")
    if tx.note:
        lines.append(f"📝 {tx.note}")
    if tx.items:
        lines.append("")
        for item in tx.items[:8]:
            qty = f"{item.qty:g}× " if item.qty and item.qty != 1 else ""
            item_amount = format_amount(item.total_amount, tx.currency or household.currency)
            lines.append(f"• {qty}{item.name} — {item_amount}")
        if len(tx.items) > 8:
            lines.append(f"• … dan {len(tx.items) - 8} item lain")

    if tx.needs_review:
        lines += [
            "",
            f"⚠️ Perlu dicek (keyakinan {tx.confidence:.0%}). "
            "Aku tidak mau menyimpan angka yang salah — periksa nominal dan "
            "tanggalnya dulu.",
        ]
    elif payload.extracted_by:
        lines += ["", f"<i>dibaca oleh {payload.extracted_by}</i>"]
    return "\n".join(lines)


def saved_text(view: TransactionView, *, household: Household, month_total_minor: int) -> str:
    lines = [
        "✅ Tersimpan",
        "",
        f"{view.category_icon} {format_amount(view.amount_minor, view.currency)}"
        f" · {view.merchant or view.category_name}",
        f"📅 {human_date(to_local(view.occurred_at, household.timezone))} · 👤 {view.member_name}",
    ]
    if view.items:
        lines.append(f"🧾 {len(view.items)} item")
    lines += [
        "",
        f"Bulan ini: <b>{format_amount(month_total_minor, household.currency)}</b>",
    ]
    return "\n".join(lines)


def duplicate_text(view: TransactionView, *, household: Household) -> str:
    return (
        "🧾 Struk ini sepertinya sudah pernah dicatat:\n\n"
        f"{view.category_icon} {format_amount(view.amount_minor, view.currency)}"
        f" · {view.merchant or view.category_name}\n"
        f"📅 {human_date(to_local(view.occurred_at, household.timezone))}"
        f" · 👤 {view.member_name}\n\n"
        "Kalau ini memang transaksi berbeda (misalnya beli dua kali), ketik /cancel lalu kirim "
        "ulang fotonya dengan keterangan tambahan."
    )
