"""Month windows and the date guessing that receipts need."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from hb_core.time import (
    MonthPeriod,
    human_date,
    parse_datetime,
    parse_day_month,
    to_local,
)


def test_month_parse_and_key() -> None:
    period = MonthPeriod.parse("2026-10")
    assert (period.year, period.month) == (2026, 10)
    assert period.key == "2026-10"
    assert period.label == "Oktober 2026"
    assert period.short_label == "Okt 2026"


def test_empty_means_current_month() -> None:
    assert MonthPeriod.parse(None).key == MonthPeriod.current().key


def test_invalid_month_raises() -> None:
    with pytest.raises(ValueError):
        MonthPeriod.parse("2026-13")
    with pytest.raises(ValueError):
        MonthPeriod.parse("October")


def test_month_navigation_across_year_boundaries() -> None:
    assert MonthPeriod(2026, 12).next() == MonthPeriod(2027, 1)
    assert MonthPeriod(2026, 1).previous() == MonthPeriod(2025, 12)
    assert MonthPeriod(2026, 1).shift(-2) == MonthPeriod(2025, 11)
    assert MonthPeriod(2026, 8).shift(5) == MonthPeriod(2027, 1)


def test_last_day_handles_leap_years() -> None:
    assert MonthPeriod(2026, 2).last_day() == date(2026, 2, 28)
    assert MonthPeriod(2028, 2).last_day() == date(2028, 2, 29)
    assert MonthPeriod(2026, 10).last_day() == date(2026, 10, 31)


def test_bounds_are_half_open_and_jakarta_local() -> None:
    period = MonthPeriod(2026, 10)
    start, end = period.bounds_utc()
    # Jakarta is UTC+7 all year, so the month starts at 17:00 UTC the day before.
    assert start == datetime(2026, 9, 30, 17, 0, tzinfo=UTC)
    assert end == datetime(2026, 10, 31, 17, 0, tzinfo=UTC)


def test_contains_uses_local_boundaries() -> None:
    period = MonthPeriod(2026, 10)
    # 2026-10-31T18:00Z is already 1 November in Jakarta.
    assert period.contains(datetime(2026, 10, 31, 16, 59, tzinfo=UTC))
    assert not period.contains(datetime(2026, 10, 31, 17, 0, tzinfo=UTC))


def test_day_month_guesses_the_most_recent_past_year() -> None:
    now = datetime(2026, 10, 27, 12, 0, tzinfo=to_local(datetime(2026, 10, 27)).tzinfo)
    assert parse_day_month("12/10", now=now) == date(2026, 10, 12)
    assert parse_day_month("12-10-2025", now=now) == date(2025, 10, 12)

    later_year = datetime(2027, 2, 3, 12, 0, tzinfo=now.tzinfo)
    assert parse_day_month("12/10", now=later_year) == date(2026, 10, 12)
    # A near-future day is still allowed (receipts dated tomorrow happen).
    assert parse_day_month("29/10", now=now) == date(2026, 10, 29)


def test_parse_datetime_variants() -> None:
    assert parse_datetime("2026-10-12 19:30").hour == 19
    assert parse_datetime("12/10/2026 08:05").minute == 5
    assert parse_datetime("12/10").hour == 12  # midday default, never 00:00


def test_human_date() -> None:
    assert human_date(date(2026, 10, 27)) == "27 Okt 2026"
    assert human_date(datetime(2026, 10, 27, 20, 0, tzinfo=UTC)) == "28 Okt 2026"
