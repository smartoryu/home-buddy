"""A sentence → draft.

Two paths, same output:

* the AI router, when a provider is configured;
* a deterministic fallback that pulls the first amount out of the text, so "makan siang 45rb"
  still works with no key, no network, or a provider outage. The fallback always lands below the
  confidence gate, so the draft opens with the amount visible and nothing is saved silently.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.services import ledger
from hb_ai.extract import ExtractionOptions, extract_text
from hb_ai.router import AIError, Extraction, Runner
from hb_core import (
    DEFAULT_TIMEZONE,
    AmountParseError,
    CategoryKind,
    DatedBatch,
    ExtractedTransaction,
    TransactionSource,
    guess_category,
    parse_amount,
    utcnow,
)
from hb_db.models import Draft, Household, User


class TextParseError(Exception):
    """The text did not contain a usable amount, with a message the user can act on."""


NO_AMOUNT_HINT = (
    "Aku belum menemukan nominalnya. 🙏\n\n"
    "Coba tulis jumlahnya, misalnya:\n"
    "• <i>makan siang 45rb di sate taichan</i>\n"
    "• <i>bensin 100.000</i>\n"
    "• <i>gajian 8jt</i>"
)

EXTRACTION_FAILED_HINT = (
    "😵 Model AI-nya sedang tidak bisa dihubungi, dan aku tidak menemukan nominal di teksmu.\n\n"
    "Coba tulis angka yang jelas: <i>belanja 120rb</i>."
)


@dataclass(slots=True)
class TextDraft:
    draft: Draft
    extraction: Extraction[ExtractedTransaction] | None
    used_fallback: bool


def detect_batch(
    text: str, *, household: Household, now: datetime | None = None
) -> DatedBatch | None:
    """A message that starts with a date and lists one expense per line.

    Deterministic and model-free on purpose: the user already did the hard work of splitting the
    lines, and reading their own numbers cannot hallucinate an amount.
    """
    from hb_core.batch import parse_dated_batch

    return parse_dated_batch(
        text,
        now=now,
        tz_name=household.timezone,
        currency=household.currency,
    )


def fallback_extraction(
    text: str,
    *,
    now: datetime | None = None,
    currency: str = "IDR",
    tz_name: str = DEFAULT_TIMEZONE,
) -> ExtractedTransaction | None:
    """Pull an amount and a category out of plain text, without any model.

    Confidence is deliberately low (0.45) — this path exists so a broken AI does not stop the
    household from recording anything, not to pretend it understood the sentence.
    """
    moment = now or utcnow()

    amount: int | None = None
    for token in _amount_candidates(text):
        try:
            amount = parse_amount(token, currency=currency)
        except AmountParseError:
            continue
        if 0 < amount < 1_000_000_000_000:
            break
        amount = None
    if amount is None:
        return None

    lowered = text.lower()
    income_markers = ("gaji", "gajian", "bonus", "thr", "dapat transfer", "dijual", "refund")
    kind = (
        CategoryKind.INCOME
        if any(marker in lowered for marker in income_markers)
        else CategoryKind.EXPENSE
    )
    category = guess_category(lowered, kind=kind)

    return ExtractedTransaction(
        amount=amount,
        currency=currency,
        occurred_at=moment,
        merchant=None,
        category_slug=category.slug,
        kind=kind,
        note=text.strip()[:500],
        confidence=0.45,
    )


#: In a group the bot reads only messages that start with this word AND contain an amount.
GROUP_TRIGGER = "catat"


def strip_group_trigger(text: str) -> str | None:
    """The text after a leading ``catat``, or ``None`` when the trigger is not there.

    ``"catat makan 45rb"`` → ``"makan 45rb"``; ``"catat"`` alone → ``""``. Case-insensitive on the
    first word only; anything after it is left exactly as typed.
    """
    stripped = text.strip()
    if not stripped:
        return None
    parts = stripped.split(None, 1)
    if parts[0].lower() != GROUP_TRIGGER:
        return None
    return parts[1].strip() if len(parts) > 1 else ""


def has_amount(text: str, *, currency: str = "IDR") -> bool:
    """Whether the text contains a usable amount, read without any model."""
    for token in _amount_candidates(text):
        try:
            amount = parse_amount(token, currency=currency)
        except AmountParseError:
            continue
        if 0 < amount < 1_000_000_000_000:
            return True
    return False


def is_group_entry(text: str, *, currency: str = "IDR") -> bool:
    """A group-chat entry needs the trigger word **and** an amount. Everything else is chit-chat.

    ``catat`` with no amount is not an entry either — the handler answers that with a hint (the
    person clearly addressed the bot). An amount without ``catat`` is ignored silently.
    """
    body = strip_group_trigger(text)
    return body is not None and has_amount(body, currency=currency)


def _amount_candidates(text: str) -> list[str]:
    """Words that look like they carry a number, longest first (``Rp 45.000`` before ``45``)."""
    words = text.replace("\n", " ").split()
    candidates: list[str] = []
    for index, word in enumerate(words):
        if not any(ch.isdigit() for ch in word):
            continue
        previous = words[index - 1] if index else ""
        if previous.lower().rstrip(".") in {"rp", "idr"}:
            candidates.append(f"{previous} {word}")
        candidates.append(word)
    return candidates


async def draft_from_text(
    session: AsyncSession,
    *,
    user: User,
    household: Household,
    chat_id: int,
    text: str,
    ai_router: Runner | None,
    now: datetime | None = None,
) -> TextDraft:
    options = ExtractionOptions(
        currency=household.currency,
        timezone=household.timezone,
        now=now,
    )

    extraction: Extraction[ExtractedTransaction] | None = None
    if ai_router is not None:
        try:
            extraction = await extract_text(ai_router, text, options=options)
        except AIError:
            extraction = None

    used_fallback = extraction is None
    if extraction is None:
        fallback = fallback_extraction(
            text,
            now=now,
            currency=household.currency,
            tz_name=household.timezone,
        )
        if fallback is None:
            raise TextParseError(EXTRACTION_FAILED_HINT if ai_router else NO_AMOUNT_HINT)
        extracted = fallback
        extracted_by = "fallback"
    else:
        extracted = extraction.data
        extracted_by = extraction.signature

    draft = await ledger.create_draft(
        session,
        user=user,
        household=household,
        chat_id=chat_id,
        extracted=extracted,
        source=TransactionSource.TEXT,
        extracted_by=extracted_by,
    )
    return TextDraft(draft=draft, extraction=extraction, used_fallback=used_fallback)
