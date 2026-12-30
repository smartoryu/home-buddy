"""Reading a reply meant as a correction: 'salah, 54rb', 'kategori transport', 'kemarin', 'di
indomaret', 'hapus'.

Deterministic on purpose — a correction is a short, structured sentence, and the person who typed
it wants to know exactly what will change. The result is a (field, raw value) pair that
:func:`finance_bot.services.edits.edit_transaction_field` already knows how to apply, so every
correction is attributed and logged in ``transaction_edits`` exactly like one made with the Ubah
button.
"""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from hb_core import (
    CATEGORIES_BY_SLUG,
    DEFAULT_TIMEZONE,
    find_amount,
    to_local,
    utcnow,
)

#: What a reply can say. ``void`` deletes (voice) the transaction; the rest are normal edits.
CORRECTION_FIELDS = ("amount", "category", "date", "merchant", "note", "account", "void")

_VOID_WORDS = frozenset({"hapus", "batal", "batalkan", "void", "hapus saja", "batal saja"})
_CATEGORY_PREFIX_RE = re.compile(r"^(?:ganti\s+|jadi\s+)?kategori\s*:?\s*(.+)$", re.IGNORECASE)
_DATE_PREFIX_RE = re.compile(r"^(?:tgl\.?|tanggal)\s+(\d{1,2})$", re.IGNORECASE)
_SLASH_DATE_RE = re.compile(r"^\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NOTE_PREFIX_RE = re.compile(
    r"^(?:ganti\s+|ubah\s+)?(?:catatan|catatannya|note|notes)\s*:?\s*(.+)$", re.IGNORECASE
)
_ACCOUNT_PREFIX_RE = re.compile(
    r"^(?:ganti\s+|pindah\s+|pakai\s+)?(?:akun|akunnya|rekening|dompet|wallet|account)\s*:?\s*(.+)$",
    re.IGNORECASE,
)
_MERCHANT_PREFIX_RE = re.compile(r"^(?:di|ke|toko|tokonya|merchant)\s*:?\s*(.+)$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Correction:
    field: str
    raw: str = ""


def _category_slug(text: str) -> str | None:
    wanted = " ".join(text.split()).strip().lower()
    if not wanted:
        return None
    for slug, category in CATEGORIES_BY_SLUG.items():
        if wanted in {slug, category.name.lower()}:
            return str(slug)
    return None


def _resolve_date(text: str, *, now: datetime | None, tz_name: str) -> str | None:
    """``kemarin`` / ``hari ini`` / ``tgl 25`` as DD/MM/YYYY, or a date the user typed as is."""
    low = " ".join(text.split()).lower()
    today = to_local(now or utcnow(), tz_name).date()
    if low in {"kemarin", "kmrn"}:
        day = today - timedelta(days=1)
        return f"{day.day:02d}/{day.month:02d}/{day.year}"
    if low in {"hari ini", "tadi", "sekarang"}:
        return f"{today.day:02d}/{today.month:02d}/{today.year}"
    match = _DATE_PREFIX_RE.match(low)
    if match is not None:
        wanted = int(match.group(1))
        year, month = today.year, today.month
        if not 1 <= wanted <= 31:
            return None
        day = min(wanted, monthrange(year, month)[1])
        if date(year, month, day) > today:
            # "tgl 25" said on the 5th most likely means the 25th of last month.
            month -= 1
            if month == 0:
                month, year = 12, year - 1
            day = min(wanted, monthrange(year, month)[1])
        resolved = date(year, month, day)
        return f"{resolved.day:02d}/{resolved.month:02d}/{resolved.year}"
    if _SLASH_DATE_RE.match(low) or _ISO_DATE_RE.match(low):
        return low
    return None


def parse_correction(
    text: str,
    *,
    currency: str = "IDR",
    now: datetime | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> Correction | None:
    """What the reply asks to change, or ``None`` when it cannot be read as a correction."""
    norm = " ".join(text.split()).strip()
    if not norm:
        return None
    low = norm.lower()

    if low in _VOID_WORDS or low.split()[0] in {"hapus", "batal"}:
        return Correction("void")

    match = _CATEGORY_PREFIX_RE.match(low)
    if match is not None:
        slug = _category_slug(match.group(1))
        return Correction("category", slug) if slug else None
    bare = _category_slug(low)
    if bare is not None:
        return Correction("category", bare)

    match = _NOTE_PREFIX_RE.match(norm)
    if match is not None:
        note = " ".join(match.group(1).split())
        return Correction("note", note) if note else None
    match = _ACCOUNT_PREFIX_RE.match(norm)
    if match is not None:
        account = " ".join(match.group(1).split())
        return Correction("account", account) if account else None

    resolved_date = _resolve_date(low, now=now, tz_name=tz_name)
    if resolved_date is not None:
        return Correction("date", resolved_date)

    match = _MERCHANT_PREFIX_RE.match(norm)
    if match is not None:
        merchant = " ".join(match.group(1).split())
        return Correction("merchant", merchant) if merchant else None

    if find_amount(norm, currency=currency) is not None:
        return Correction("amount", norm)
    return None
