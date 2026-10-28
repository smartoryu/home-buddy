"""A date-led, multi-line message → several transactions on that date.

People batch their receipts in one message:

    26 Oktober
    Bubur 16rb
    Bensin 200rb
    Ramen hakata 159rb

The first line is a heading, every following line is its own expense on that date. This module
turns that shape into structured entries with no model involved, so it works offline, costs
nothing and cannot hallucinate a number — the amounts are read from the user's own text.

Anything that does not look like this shape returns ``None`` and falls through to the normal
single-expense path.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time

from hb_core.categories import CategoryKind, guess_category
from hb_core.models import ExtractedTransaction
from hb_core.money import AmountParseError, parse_amount
from hb_core.time import DEFAULT_TIMEZONE, parse_spoken_date, tz

#: Lines that summarise the batch instead of being an entry of their own.
SUMMARY_PREFIXES = (
    "total",
    "jumlah",
    "subtotal",
    "sub total",
    "grand total",
    "keseluruhan",
    "catatan",
    "note",
    "nb",
)

#: Bullets and numbering people put in front of each line.
_BULLET_RE = re.compile(r"^(?:[-*•·>]+|\d{1,2}[.)])\s*")

#: Every number-ish token in a line, with an optional Indonesian scale suffix.
_AMOUNT_RE = re.compile(r"\d[\d.,]*\s*(?:ribu|juta|miliar|rb|jt|k|m|b)?", re.IGNORECASE)

#: "2 porsi", "3 bungkus", "500 gram" — quantity, not the thing bought.
_QUANTITY_RE = re.compile(
    r"^\d+\s*(?:porsi|buah|biji|bungkus|pcs|gelas|botol|kg|gram|liter|pak|kotak|papan|lembar|bungkus)\s+",
    re.IGNORECASE,
)

#: Words that carry no merchant meaning on their own.
_FILLER = (
    "di",
    "ke",
    "dari",
    "untuk",
    "buat",
    "beli",
    "bayar",
    "belanja",
    "keluar",
    "abis",
    "habis",
    "= ",
    "-",
    ":",
)

INCOME_MARKERS = (
    "gaji",
    "gajian",
    "bonus",
    "thr",
    "dapat transfer",
    "dijual",
    "refund",
    "cashback",
)

#: Parsed from the user's own line breaks: worth reviewing, but not as uncertain as a model guess.
BATCH_CONFIDENCE = 0.6


@dataclass(frozen=True, slots=True)
class DatedBatch:
    """The heading's date plus one entry per line."""

    occurred_on: date
    entries: tuple[ExtractedTransaction, ...]
    skipped: tuple[str, ...] = ()

    @property
    def total(self) -> int:
        return sum(entry.amount for entry in self.entries)

    @property
    def is_usable(self) -> bool:
        return len(self.entries) >= 2

    def occurred_at(self, tz_name: str = DEFAULT_TIMEZONE) -> datetime:
        """Midday on that date — a receipt without a time is never logged at 00:00."""
        return datetime.combine(self.occurred_on, time(12, 0), tzinfo=tz(tz_name))


def detect_kind(text: str) -> CategoryKind:
    lowered = text.lower()
    return (
        CategoryKind.INCOME
        if any(marker in lowered for marker in INCOME_MARKERS)
        else CategoryKind.EXPENSE
    )


def find_amount(text: str, *, currency: str = "IDR") -> int | None:
    """The amount a line is talking about.

    Last candidate wins: "2 porsi sate 45rb" is forty-five thousand, not two. A candidate must
    look like real money — a scale suffix ("rb", "jt"), a thousands separator, or four-plus digits
    — otherwise the line has no amount at all. That is what keeps "2 porsi" from becoming a Rp 2
    transaction.
    """
    candidates: list[tuple[int, str]] = []
    for match in _AMOUNT_RE.finditer(text):
        token = match.group(0).strip()
        try:
            value = parse_amount(token, currency=currency)
        except AmountParseError:
            continue
        if value <= 0:
            continue
        looks_like_money = bool(match.group(0)[-1:].isalpha()) or "." in token or "," in token
        looks_like_money = looks_like_money or len(re.sub(r"\D", "", token)) >= 4
        candidates.append((value, token if looks_like_money else ""))

    if not candidates:
        return None

    for value, marker in reversed(candidates):
        if marker:
            return value
    return None


def line_merchant(line: str, *, amount: int | None = None) -> str | None:
    """Strip the bullet, the amount and the filler words; what is left is the merchant."""
    text = _BULLET_RE.sub("", line).strip()
    if amount is not None:
        for match in _AMOUNT_RE.finditer(text):
            try:
                if parse_amount(match.group(0).strip()) == amount:
                    text = f"{text[: match.start()]} {text[match.end() :]}"
                    break
            except AmountParseError:
                continue
    text = _QUANTITY_RE.sub("", text)
    text = re.sub(r"\s*[=:]\s*$", "", text)
    words = [word for word in re.split(r"\s+", text.strip(" -–—:•·=")) if word]
    words = [word for word in words if word.lower() not in _FILLER]
    cleaned = " ".join(words).strip()
    if not cleaned:
        return None
    return cleaned[:120].capitalize() if cleaned.islower() else cleaned[:120]


def parse_dated_batch(
    text: str,
    *,
    now: datetime | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
    currency: str = "IDR",
) -> DatedBatch | None:
    """Return the batch if the message is "date heading + one expense per line", else ``None``."""
    lines = [line.strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    if len(lines) < 3:  # a heading and at least two entries — one entry is a normal message
        return None

    occurred_on = parse_spoken_date(lines[0], now=now, tz_name=tz_name)
    if occurred_on is None:
        return None

    entries: list[ExtractedTransaction] = []
    skipped: list[str] = []
    for raw in lines[1:]:
        body = _BULLET_RE.sub("", raw).strip()
        if not body or body.lower().startswith(SUMMARY_PREFIXES):
            skipped.append(raw)
            continue

        amount = find_amount(body, currency=currency)
        if amount is None:
            skipped.append(raw)
            continue

        kind = detect_kind(body)
        category = guess_category(body, kind=kind)
        entries.append(
            ExtractedTransaction(
                amount=amount,
                currency=currency,
                occurred_at=datetime.combine(occurred_on, time(12, 0), tzinfo=tz(tz_name)),
                merchant=line_merchant(body, amount=amount),
                category_slug=category.slug,
                kind=kind,
                items=[],
                note=None,
                confidence=BATCH_CONFIDENCE,
            )
        )

    if not entries:
        return None
    return DatedBatch(occurred_on=occurred_on, entries=tuple(entries), skipped=tuple(skipped))


def split_lines(text: str) -> list[str]:
    """The non-empty lines of a message, bullets stripped — handy for tests and previews."""
    return [
        _BULLET_RE.sub("", line).strip()
        for line in (raw.strip() for raw in text.splitlines())
        if line
    ]


__all__ = [
    "BATCH_CONFIDENCE",
    "INCOME_MARKERS",
    "DatedBatch",
    "detect_kind",
    "find_amount",
    "line_merchant",
    "parse_dated_batch",
    "split_lines",
]
