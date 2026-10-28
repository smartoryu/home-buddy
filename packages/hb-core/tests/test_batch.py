"""Date-led multi-line messages: the parsing rule and its edge cases."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from hb_core.batch import (
    detect_kind,
    find_amount,
    line_merchant,
    parse_dated_batch,
    split_lines,
)
from hb_core.categories import CategoryKind

JAKARTA = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 10, 27, 12, 0, tzinfo=JAKARTA)

USER_EXAMPLE = """26 Oktober
Bubur 16rb
Bensin 200rb
Ramen hakata 159rb"""


def test_the_example_from_the_request() -> None:
    batch = parse_dated_batch(USER_EXAMPLE, now=NOW)

    assert batch is not None
    assert batch.occurred_on == date(2026, 10, 26)
    assert [entry.amount for entry in batch.entries] == [16_000, 200_000, 159_000]
    assert [entry.merchant for entry in batch.entries] == ["Bubur", "Bensin", "Ramen hakata"]
    assert [entry.category_slug for entry in batch.entries] == ["makan", "transport", "makan"]
    assert batch.total == 375_000
    assert batch.is_usable


def test_every_entry_lands_on_the_heading_date_at_midday() -> None:
    batch = parse_dated_batch(USER_EXAMPLE, now=NOW)

    assert batch is not None
    for entry in batch.entries:
        assert entry.occurred_at is not None
        assert entry.occurred_at.date() == date(2026, 10, 26)
        assert entry.occurred_at.hour == 12
        assert entry.occurred_at.utcoffset() is not None


@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        ("26 Oktober", date(2026, 10, 26)),
        ("26 Okt", date(2026, 10, 26)),
        ("26 Oktober 2026", date(2026, 10, 26)),
        ("Tanggal 26 Oktober", date(2026, 10, 26)),
        ("tgl 26/10", date(2026, 10, 26)),
        ("26/10/2025", date(2025, 10, 26)),
        ("26-10-2025", date(2025, 10, 26)),
        ("26 oktober", date(2026, 10, 26)),
    ],
)
def test_heading_formats(heading: str, expected: date) -> None:
    batch = parse_dated_batch(f"{heading}\nbubur 16rb\nbensin 200rb", now=NOW)
    assert batch is not None and batch.occurred_on == expected


def test_a_bare_future_month_rolls_back_a_year() -> None:
    # "26 Desember" read in October 2026 is last December, not next month.
    batch = parse_dated_batch("26 Desember\nbubur 16rb\nbensin 200rb", now=NOW)
    assert batch is not None and batch.occurred_on == date(2025, 12, 26)


def test_same_month_future_day_stays_this_year() -> None:
    batch = parse_dated_batch("29 Oktober\nbubur 16rb\nbensin 200rb", now=NOW)
    assert batch is not None and batch.occurred_on == date(2026, 10, 29)


def test_not_a_batch() -> None:
    assert parse_dated_batch("makan siang 45rb", now=NOW) is None
    assert parse_dated_batch("26 Oktober", now=NOW) is None  # heading only
    assert (
        parse_dated_batch("26 Oktober\nbubur 16rb", now=NOW) is None
    )  # one entry = normal message
    assert parse_dated_batch("Bubur 16rb\nBensin 200rb", now=NOW) is None  # no heading
    assert parse_dated_batch("catatan\nbubur 16rb\nbensin 200rb", now=NOW) is None


def test_summary_lines_are_skipped_not_recorded() -> None:
    batch = parse_dated_batch(
        """26 Oktober
Bubur 16rb
Bensin 200rb
Total 216rb""",
        now=NOW,
    )

    assert batch is not None
    assert len(batch.entries) == 2
    assert batch.skipped == ("Total 216rb",)


def test_lines_without_an_amount_are_skipped() -> None:
    batch = parse_dated_batch(
        """26 Oktober
Bubur 16rb
— struk hilang —
Bensin 200rb""",
        now=NOW,
    )

    assert batch is not None
    assert [entry.amount for entry in batch.entries] == [16_000, 200_000]
    assert len(batch.skipped) == 1


def test_bullets_and_numbering_are_stripped() -> None:
    batch = parse_dated_batch(
        """26 Oktober
- Bubur 16rb
* Bensin 200rb
2. Ramen 159rb""",
        now=NOW,
    )

    assert batch is not None
    assert [entry.merchant for entry in batch.entries] == ["Bubur", "Bensin", "Ramen"]


def test_income_lines_are_detected() -> None:
    batch = parse_dated_batch(
        """26 Oktober
Gaji 8jt
Bonus 1jt""",
        now=NOW,
    )

    assert batch is not None
    assert all(entry.kind is CategoryKind.INCOME for entry in batch.entries)
    assert [entry.category_slug for entry in batch.entries] == ["gaji", "gaji"]


def test_currency_is_carried_through() -> None:
    # In a zero-decimal currency a bare small number is not money, so cents must be explicit.
    batch = parse_dated_batch("26 Oktober\nkopi 5.50\nteh 3.25", now=NOW, currency="USD")

    assert batch is not None
    assert [entry.amount for entry in batch.entries] == [550, 325]
    assert batch.entries[0].currency == "USD"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Bubur 16rb", 16_000),
        ("Bensin 200rb", 200_000),
        ("2 porsi sate 45rb", 45_000),  # the money wins over the quantity
        ("es teh 5.000", 5_000),
        ("Ramen hakata 159rb", 159_000),
        ("kopi 1,5jt", 1_500_000),
        ("belanja Rp 45.000", 45_000),
        ("tanpa nominal", None),
        ("2 porsi", None),  # a number that is not money
    ],
)
def test_find_amount(line: str, expected: int | None) -> None:
    assert find_amount(line) == expected


@pytest.mark.parametrize(
    ("line", "amount", "expected"),
    [
        ("Bubur 16rb", 16_000, "Bubur"),
        ("- Bensin 200rb", 200_000, "Bensin"),
        ("2 porsi sate 45rb", 45_000, "Sate"),
        ("di warung bu tini 45rb", 45_000, "Warung bu tini"),
        ("Ramen hakata 159rb", 159_000, "Ramen hakata"),
        ("beli kopi 25rb", 25_000, "Kopi"),
        ("45rb", 45_000, None),
    ],
)
def test_line_merchant(line: str, amount: int, expected: str | None) -> None:
    assert line_merchant(line, amount=amount) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("gajian 8jt", CategoryKind.INCOME),
        ("dapat transfer 200rb", CategoryKind.INCOME),
        ("bensin 200rb", CategoryKind.EXPENSE),
    ],
)
def test_detect_kind(text: str, expected: CategoryKind) -> None:
    assert detect_kind(text) == expected


def test_split_lines() -> None:
    assert split_lines("26 Oktober\n\n- a 1rb\n2. b 2rb\n") == ["26 Oktober", "a 1rb", "b 2rb"]
