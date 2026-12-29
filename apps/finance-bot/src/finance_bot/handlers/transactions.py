"""Receipt photos → draft → Save.

The handler does four things: download, deduplicate, extract, render. Everything that touches the
ledger lives in :mod:`finance_bot.services.ledger` so it can be tested without Telegram.
"""

from __future__ import annotations

import io
import logging
from typing import Any
from uuid import UUID

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.config import Settings
from finance_bot.keyboards.draft import (
    account_keyboard,
    batch_keyboard,
    category_keyboard,
    draft_keyboard,
    parse_draft_id,
)
from finance_bot.middlewares import GROUP_CHAT_TYPES
from finance_bot.services import ledger
from finance_bot.services import text as text_service
from hb_ai.router import AIError, Extraction, Runner
from hb_core import (
    ExtractedTransaction,
    TransactionSource,
    format_amount,
    human_date,
    to_local,
)
from hb_db.models import Draft, Household, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories.categories import resolve

logger = logging.getLogger(__name__)
router = Router(name="transactions")

NO_AI_HINT = (
    "Aku belum punya akses ke model AI, jadi struk belum bisa dibaca otomatis. 🙏\n\n"
    "Kamu masih bisa mencatat manual: kirim teks seperti <i>makan siang 45rb</i> "
    "atau tulis nominalnya saja."
)

GROUP_NEED_AMOUNT_HINT = (
    "Aku sudah siap mencatat, tapi nominalnya belum ada. 🙂\n"
    "Tulis juga jumlahnya, contoh: <code>catat makan siang 45rb</code>"
)


def _is_group(message: Message) -> bool:
    return getattr(message.chat, "type", "private") in GROUP_CHAT_TYPES


def _reply_kwargs(message: Message) -> dict[str, Any]:
    """In a group every answer threads onto the message that caused it; private chat as before."""
    if not _is_group(message):
        return {}
    return {"reply_to_message_id": message.message_id, "allow_sending_without_reply": True}


@router.message(F.photo)
async def receipt_photo(
    message: Message,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    settings: Settings,
    ai_router: Runner | None,
    bot: Bot,
) -> None:
    reply = _reply_kwargs(message)
    if user is None or household is None:
        await message.answer("Ketik /start dulu ya, biar aku tahu kamu siapa. 🙂", **reply)
        return
    if _is_group(message) and text_service.strip_group_trigger(message.caption or "") is None:
        # Family photos are not receipts: in a group a photo is read only with a "catat" caption.
        return
    if ai_router is None:
        await message.answer(NO_AI_HINT, **reply)
        return

    assert message.photo
    largest = message.photo[-1]
    if largest.file_size and largest.file_size > settings.max_receipt_bytes:
        await message.answer(
            "Fotonya terlalu besar untuk kubaca (maksimal 20 MB). "
            "Coba kirim ulang sebagai foto biasa, bukan file.",
            **reply,
        )
        return

    status = await message.answer("⏳ Membaca struk…", **reply)

    buffer = io.BytesIO()
    await bot.download(largest.file_id, destination=buffer)
    image = buffer.getvalue()
    sha256 = ledger.sha256_of(image)

    existing = await ledger.duplicate_transaction(session, household_id=household.id, sha256=sha256)
    if existing is not None:
        await status.edit_text(ledger.duplicate_text(existing, household=household))
        return

    try:
        extraction = await ledger_extract(ai_router, image, household)
    except AIError as exc:
        logger.warning("receipt extraction failed: %s", exc)
        await status.edit_text(
            "😵 Aku gagal membaca struk ini — mungkin fotonya blur, miring, atau "
            "modelnya sedang tidak bisa dihubungi.\n\n"
            "Coba foto ulang dengan pencahayaan lebih baik, atau catat manual: "
            "<i>belanja 120rb di indomaret</i>."
        )
        return

    draft = await ledger.create_draft(
        session,
        user=user,
        household=household,
        chat_id=message.chat.id,
        extracted=extraction.data,
        source=TransactionSource.PHOTO,
        telegram_file_id=largest.file_id,
        sha256=sha256,
        extracted_by=extraction.signature,
    )

    payload = ledger.payload_of(draft)
    category_label = extraction.data.category.label
    accounts = await ledger.account_options(session, household)

    await status.edit_text(
        ledger.draft_text(payload, household=household, category_label=category_label)
        + "\n\n<i>Simpan, ubah, atau buang?</i>",
        reply_markup=draft_keyboard(
            draft,
            accounts=accounts,
            needs_review=extraction.data.needs_review,
            currency=household.currency,
        ),
    )
    await drafts_repo.set_draft_message(session, draft, status.message_id)


async def ledger_extract(
    ai_router: Runner, image: bytes, household: Household
) -> Extraction[ExtractedTransaction]:
    """Small seam so tests can stub the extraction without building a Router."""
    from hb_ai.extract import ExtractionOptions, extract_receipt

    return await extract_receipt(
        ai_router,
        image,
        mime="image/jpeg",
        options=ExtractionOptions(
            currency=household.currency,
            timezone=household.timezone,
        ),
    )


@router.message(F.text & ~F.text.startswith("/"))
async def chat_expense(
    message: Message,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    ai_router: Runner | None,
) -> None:
    """Any plain sentence with money in it becomes a draft.

    Commands are excluded, and the household router runs first, so the "nama rumah" answer is
    already consumed by its FSM handler before this one is reached.
    """
    reply = _reply_kwargs(message)
    if user is None or household is None:
        await message.answer("Ketik /start dulu ya, biar aku tahu kamu siapa. 🙂", **reply)
        return

    raw = (message.text or "").strip()
    if _is_group(message):
        # In a group: "catat" AND an amount. No trigger and we stay quiet (chit-chat); the
        # trigger without an amount gets one short hint, because the person addressed the bot.
        body = text_service.strip_group_trigger(raw)
        if body is None:
            return
        if not body or not text_service.has_amount(body, currency=household.currency):
            await message.answer(GROUP_NEED_AMOUNT_HINT, **reply)
            return
        raw = body

    if len(raw) < 3:
        await message.answer("Ceritakan pengeluarannya: <i>makan siang 45rb</i>.", **reply)
        return

    # A date-led list is a batch: one transaction per line, all on that date.
    batch = text_service.detect_batch(raw, household=household)
    if batch is not None and batch.is_usable:
        batch_id, drafts = await ledger.create_batch_drafts(
            session,
            user=user,
            household=household,
            chat_id=message.chat.id,
            batch=batch,
        )
        sent = await message.answer(
            ledger.batch_text(drafts, household=household, skipped=batch.skipped),
            reply_markup=batch_keyboard(batch_id.hex),
            **reply,
        )
        for draft in drafts:
            await drafts_repo.set_draft_message(session, draft, sent.message_id)
        return

    try:
        result = await text_service.draft_from_text(
            session,
            user=user,
            household=household,
            chat_id=message.chat.id,
            text=raw,
            ai_router=ai_router,
        )
    except text_service.TextParseError as exc:
        await message.answer(str(exc), **reply)
        return

    payload = ledger.payload_of(result.draft)
    accounts = await ledger.account_options(session, household)

    note = ""
    if result.used_fallback:
        note = (
            "\n\n<i>Aku mencatat ini dari angkanya saja karena model AI tidak tersedia — "
            "mohon cek kategori dan nominalnya.</i>"
        )

    sent = await message.answer(
        ledger.draft_text(payload, household=household)
        + note
        + "\n\n<i>Simpan, ubah, atau buang?</i>",
        reply_markup=draft_keyboard(
            result.draft,
            accounts=accounts,
            needs_review=True if result.used_fallback else payload.extracted.needs_review,
            currency=household.currency,
        ),
        **reply,
    )
    await drafts_repo.set_draft_message(session, result.draft, sent.message_id)


# --------------------------------------------------------------------------- callbacks


def _data(callback: CallbackQuery) -> str:
    return callback.data or ""


async def _batch(
    session: AsyncSession, callback: CallbackQuery, household: Household
) -> list[Draft]:
    raw = _data(callback).split(":")[2]
    try:
        batch_id = UUID(hex=parse_draft_id(raw))
    except ValueError:
        return []
    return await ledger.pending_batch(session, batch_id, household=household)


async def _load_draft(
    session: AsyncSession, raw: str, *, household: Household | None
) -> Draft | None:
    if household is None:
        return None
    try:
        draft_id = UUID(hex=parse_draft_id(raw))
    except ValueError:
        return None
    draft = await drafts_repo.get_draft(session, draft_id)
    if draft is None or draft.household_id != household.id:
        return None
    return draft


@router.callback_query(F.data.startswith("d:save:"))
async def save(
    callback: CallbackQuery,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    await callback.answer()
    if user is None or household is None or not isinstance(callback.message, Message):
        return

    draft = await _load_draft(session, _data(callback).split(":")[2], household=household)
    if draft is None:
        await callback.message.edit_text("Draf ini sudah tidak ada.")
        return

    try:
        view = await ledger.save_draft(session, draft=draft, user=user, household=household)
    except ledger.DraftError as exc:
        await callback.message.edit_text(f"⚠️ {exc}")
        return

    total = await ledger.month_total(session, household)
    await callback.message.edit_text(
        ledger.saved_text(view, household=household, month_total_minor=total)
    )


@router.callback_query(F.data.startswith("d:saveall:"))
async def save_all(
    callback: CallbackQuery,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    await callback.answer()
    if user is None or household is None or not isinstance(callback.message, Message):
        return

    drafts = await _batch(session, callback, household)
    if not drafts:
        await callback.message.edit_text("Catatan ini sudah diproses.")
        return

    saved, problems = await ledger.save_batch(
        session, drafts=drafts, user=user, household=household
    )
    if not saved:
        await callback.message.edit_text("⚠️ Tidak ada yang tersimpan.\n" + "\n".join(problems))
        return

    day = human_date(to_local(saved[0].occurred_at, household.timezone))
    total = sum(view.amount_minor for view in saved)
    month = await ledger.month_total(session, household)

    lines = [
        f"✅ {len(saved)} catatan tersimpan · {day}",
        "",
    ]
    for view in saved:
        lines.append(
            f"{view.category_icon} {format_amount(view.amount_minor, view.currency)}"
            f" · {view.merchant or view.category_name}"
        )
    lines += [
        "",
        f"<b>Total: {format_amount(total, household.currency)}</b>",
        f"Bulan ini: {format_amount(month, household.currency)}",
    ]
    if problems:
        lines += ["", "⚠️ Sebagian gagal: " + "; ".join(problems)]
    await callback.message.edit_text("\n".join(lines))


@router.callback_query(F.data.startswith("d:dropall:"))
async def discard_all(
    callback: CallbackQuery,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    await callback.answer()
    if user is None or household is None or not isinstance(callback.message, Message):
        return
    drafts = await _batch(session, callback, household)
    if not drafts:
        await callback.message.edit_text("Catatan ini sudah diproses.")
        return
    discarded = await ledger.discard_batch(session, drafts=drafts, user=user)
    await callback.message.edit_text(
        f"🗑️ {discarded} catatan dibuang. Tidak ada yang masuk ke laporan."
    )


@router.callback_query(F.data.startswith("d:drop:"))
async def discard(
    callback: CallbackQuery,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    await callback.answer()
    if user is None or household is None or not isinstance(callback.message, Message):
        return
    draft = await _load_draft(session, _data(callback).split(":")[2], household=household)
    if draft is None:
        await callback.message.edit_text("Draf ini sudah tidak ada.")
        return
    await ledger.discard_draft(session, draft=draft, user=user)
    await callback.message.edit_text("🗑️ Draf dibuang. Tidak ada yang tercatat.")


@router.callback_query(F.data.startswith("d:cats:"))
async def show_categories(
    callback: CallbackQuery,
    session: AsyncSession,
    household: Household | None,
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    draft = await _load_draft(session, _data(callback).split(":")[2], household=household)
    if draft is None:
        await callback.message.edit_text("Draf ini sudah tidak ada.")
        return
    payload = ledger.payload_of(draft)
    await callback.message.edit_reply_markup(
        reply_markup=category_keyboard(draft, kind=str(payload.extracted.kind))
    )


@router.callback_query(F.data.startswith("d:cat:"))
async def choose_category(
    callback: CallbackQuery,
    session: AsyncSession,
    household: Household | None,
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    _, _, raw, slug = _data(callback).split(":", 3)
    draft = await _load_draft(session, raw, household=household)
    if draft is None:
        await callback.message.edit_text("Draf ini sudah tidak ada.")
        return

    category = await resolve(session, household.id, slug)
    await ledger.category_change(session, draft=draft, slug=category.slug)
    payload = ledger.payload_of(draft)
    accounts = await ledger.account_options(session, household)
    await callback.message.edit_text(
        ledger.draft_text(
            payload, household=household, category_label=f"{category.icon} {category.name}"
        )
        + "\n\n<i>Simpan, ubah, atau buang?</i>",
        reply_markup=draft_keyboard(
            draft,
            accounts=accounts,
            needs_review=payload.extracted.needs_review,
            currency=household.currency,
        ),
    )


@router.callback_query(F.data.startswith("d:accts:"))
async def show_accounts(
    callback: CallbackQuery,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    draft = await _load_draft(session, _data(callback).split(":")[2], household=household)
    if draft is None:
        await callback.message.edit_text("Draf ini sudah tidak ada.")
        return
    accounts = await ledger.account_options(session, household)
    await callback.message.edit_reply_markup(reply_markup=account_keyboard(draft, accounts))
    _ = user


@router.callback_query(F.data.startswith("d:acct:"))
async def choose_account(
    callback: CallbackQuery,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    await callback.answer()
    if user is None or household is None or not isinstance(callback.message, Message):
        return
    _, _, raw, index = _data(callback).split(":", 3)
    draft = await _load_draft(session, raw, household=household)
    if draft is None:
        await callback.message.edit_text("Draf ini sudah tidak ada.")
        return

    try:
        view = await ledger.save_draft(
            session, draft=draft, user=user, household=household, account_index=int(index)
        )
    except (ledger.DraftError, ValueError) as exc:
        await callback.message.edit_text(f"⚠️ {exc}")
        return

    total = await ledger.month_total(session, household)
    await callback.message.edit_text(
        ledger.saved_text(view, household=household, month_total_minor=total)
    )


@router.callback_query(F.data.startswith("d:back:"))
async def back(
    callback: CallbackQuery,
    session: AsyncSession,
    household: Household | None,
) -> None:
    await callback.answer()
    if household is None or not isinstance(callback.message, Message):
        return
    draft = await _load_draft(session, _data(callback).split(":")[2], household=household)
    if draft is None:
        await callback.message.edit_text("Draf ini sudah tidak ada.")
        return
    payload = ledger.payload_of(draft)
    accounts = await ledger.account_options(session, household)
    await callback.message.edit_text(
        ledger.draft_text(payload, household=household) + "\n\n<i>Simpan, ubah, atau buang?</i>",
        reply_markup=draft_keyboard(
            draft,
            accounts=accounts,
            needs_review=payload.extracted.needs_review,
            currency=household.currency,
        ),
    )
