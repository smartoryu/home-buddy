"""Money parsing and rendering — the rules the whole ledger depends on."""

from __future__ import annotations

import pytest

from hb_core.money import (
    AmountParseError,
    format_amount,
    parse_amount,
    parse_optional_amount,
    split_amount,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("45rb", 45_000),
        ("45 rb", 45_000),
        ("45ribu", 45_000),
        ("45k", 45_000),
        ("45 K", 45_000),
        ("Rp 45.000", 45_000),
        ("rp45.000", 45_000),
        ("IDR 45.000", 45_000),
        ("45.000,-", 45_000),
        ("1.250.000", 1_250_000),
        ("1,250,000", 1_250_000),
        ("45,5rb", 45_500),
        ("45.5rb", 45_500),
        ("1,5jt", 1_500_000),
        ("2 juta", 2_000_000),
        ("12.500", 12_500),
        ("25000", 25_000),
        # IDR has no minor unit in practice: half-up rounding, documented and tested.
        ("Rp 1.250.000,50", 1_250_001),
        ("Rp 1.250.000,49", 1_250_000),
    ],
)
def test_parse_idr_amounts(text: str, expected: int) -> None:
    assert parse_amount(text) == expected


def test_parse_foreign_currency_keeps_cents() -> None:
    assert parse_amount("12.50", currency="USD") == 1250
    assert parse_amount("$12.50", currency="USD") == 1250


@pytest.mark.parametrize("text", ["", "makan siang", "rb", "..."])
def test_rejects_non_amounts(text: str) -> None:
    with pytest.raises(AmountParseError):
        parse_amount(text)


def test_optional_amount() -> None:
    assert parse_optional_amount(None) is None
    assert parse_optional_amount("   ") is None
    assert parse_optional_amount("25rb") == 25_000


@pytest.mark.parametrize(
    ("minor", "currency", "expected"),
    [
        (45_000, "IDR", "Rp 45.000"),
        (1_250_000, "IDR", "Rp 1.250.000"),
        (1_250, "USD", "$12.50"),
        (99, "USD", "$0.99"),
        (500, "EUR", "€5.00"),
    ],
)
def test_format(minor: int, currency: str, expected: str) -> None:
    assert format_amount(minor, currency) == expected


def test_split_amount() -> None:
    assert split_amount(45_000, "IDR") == (45_000, 0)
    assert split_amount(1_250, "USD") == (12, 50)
