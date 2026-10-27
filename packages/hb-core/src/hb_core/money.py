"""Money: parse what people type, store it as an integer.

The ledger stores ``amount_minor`` (BIGINT) plus a currency code. For IDR the minor unit *is*
the rupiah — nobody writes "Rp 45.000,00" — so ``45_000`` means forty-five thousand rupiah.
Other currencies keep their cents (``4500`` = USD 45.00).

Parsing is deliberately forgiving, because it also feeds the "AI was unavailable" fallback where
the user types the amount by hand: ``45rb``, ``45 k``, ``Rp 45.000``, ``1.250.000``, ``45.500,00``.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

#: Household default. Kept next to the money rules so it cannot drift from them.
DEFAULT_CURRENCY = "IDR"

#: Currencies whose smallest unit is the unit itself (no cents in practice).
ZERO_DECIMAL_CURRENCIES = frozenset({"IDR", "JPY", "KRW", "VND"})

_SCALES: dict[str, int] = {
    "rb": 1_000,
    "ribu": 1_000,
    "k": 1_000,
    "jt": 1_000_000,
    "juta": 1_000_000,
    "m": 1_000_000,
    "miliar": 1_000_000_000,
    "b": 1_000_000_000,
}

_CURRENCY_PREFIXES = ("rp.", "rp", "idr", "rupiah")
_AMOUNT_RE = re.compile(
    r"(?P<num>\d[\d.,]*)\s*(?P<scale>ribu|juta|miliar|rb|jt|k|m|b)?",
    re.IGNORECASE,
)
_THOUSANDS_DOT = re.compile(r"\d{1,3}(?:\.\d{3})+")
_THOUSANDS_COMMA = re.compile(r"\d{1,3}(?:,\d{3})+")


class AmountParseError(ValueError):
    """Raised when a string cannot be read as an amount."""


def normalize_amount_text(text: str) -> str:
    """Lowercase, drop currency markers and collapse separators around numbers.

    ``"Rp 45.000,-"`` → ``"45.000"``; ``"45 Ribu"`` → ``"45ribu"``.
    """
    cleaned = text.strip().lower().replace("\u00a0", " ")
    for prefix in _CURRENCY_PREFIXES:
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break
    cleaned = cleaned.replace("rupiah", "")
    # "45.000,-" and "45rb." are common in Indonesian receipts and chats.
    cleaned = re.sub(r"[,.]-+$", "", cleaned.strip())
    cleaned = cleaned.strip(" .,")
    return cleaned.replace(" ", "")


def _to_decimal(num: str) -> Decimal:
    """Turn a digit-and-separator string into a Decimal, guessing the separators."""
    if not num:
        raise AmountParseError("no digits found")

    if "." in num and "," in num:
        # The rightmost separator is the decimal one: 1.250.000,50 / 1,250,000.50
        if num.rfind(",") > num.rfind("."):
            num = num.replace(".", "").replace(",", ".")
        else:
            num = num.replace(",", "")
    elif "," in num:
        num = num.replace(",", "") if _THOUSANDS_COMMA.fullmatch(num) else num.replace(",", ".")
    elif "." in num and _THOUSANDS_DOT.fullmatch(num):
        num = num.replace(".", "")

    try:
        return Decimal(num)
    except InvalidOperation as exc:  # pragma: no cover - regex should prevent this
        raise AmountParseError(f"cannot read {num!r} as a number") from exc


def parse_amount(text: str, *, currency: str = "IDR") -> int:
    """Parse a human amount into integer minor units.

    >>> parse_amount("45rb")
    45000
    >>> parse_amount("Rp 1.250.000")
    1250000
    >>> parse_amount("45,5rb")
    45500
    >>> parse_amount("$12.50", currency="USD")
    1250
    """
    normalized = normalize_amount_text(text)
    match = _AMOUNT_RE.search(normalized)
    if match is None:
        raise AmountParseError(f"no amount in {text!r}")

    value = _to_decimal(match.group("num"))
    scale = match.group("scale")
    if scale:
        value *= _SCALES[scale.lower()]

    if currency.upper() not in ZERO_DECIMAL_CURRENCIES:
        value *= 100

    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def parse_optional_amount(text: str | None, *, currency: str = "IDR") -> int | None:
    if text is None or not text.strip():
        return None
    return parse_amount(text, currency=currency)


def format_amount(amount_minor: int, currency: str = "IDR") -> str:
    """Render minor units for a human.

    >>> format_amount(45_000)
    'Rp 45.000'
    >>> format_amount(1250, "USD")
    '$12.50'
    """
    code = currency.upper()
    if code in ZERO_DECIMAL_CURRENCIES:
        value = str(amount_minor)
        body = f"{int(value):,}".replace(",", ".")
        symbol = {"IDR": "Rp", "JPY": "¥", "KRW": "₩", "VND": "₫"}.get(code, code)
        return f"{symbol} {body}" if code == "IDR" else f"{symbol}{body}"

    whole, cents = divmod(abs(amount_minor), 100)
    sign = "-" if amount_minor < 0 else ""
    body = f"{whole:,}"
    symbol = {"USD": "$", "EUR": "€", "GBP": "£", "SGD": "S$"}.get(code, f"{code} ")
    if code in {"USD", "GBP"}:
        return f"{sign}{symbol}{body}.{cents:02d}"
    return f"{sign}{symbol}{body}.{cents:02d}"


def split_amount(amount_minor: int, currency: str = "IDR") -> tuple[int, int]:
    """Return ``(whole, fraction)`` — useful for CSV and for editing one field at a time."""
    if currency.upper() in ZERO_DECIMAL_CURRENCIES:
        return amount_minor, 0
    return divmod(amount_minor, 100)
