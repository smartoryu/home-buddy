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


# --------------------------------------------------------------------------- WeekPeriod


def test_week_from_date_key_and_labels() -> None:
    from hb_core.time import WeekPeriod

    # 2026-12-29 is a Tuesday in ISO week 53 of 2026 (2026 has 53 ISO weeks).
    week = WeekPeriod.from_date(date(2026, 12, 29))
    assert (week.year, week.week) == (2026, 53)
    assert week.key == "2026-W53"
    assert week.label == "Minggu 53, 2026"
    assert week.first_day() == date(2026, 12, 28)
    assert week.last_day() == date(2027, 1, 3)
    assert week.short_label == "28 Des 2026 – 3 Jan 2027"


def test_week_navigation_crosses_years() -> None:
    from hb_core.time import WeekPeriod

    first = WeekPeriod(2027, 1)
    assert first.previous() == WeekPeriod(2026, 53)
    assert WeekPeriod(2026, 53).next() == WeekPeriod(2027, 1)
    assert WeekPeriod(2026, 1).shift(-1) == WeekPeriod(2025, 52)
    assert WeekPeriod(2026, 10).shift(3) == WeekPeriod(2026, 13)


def test_week_parse_and_invalid() -> None:
    from hb_core.time import WeekPeriod

    assert WeekPeriod.parse("2026-W52") == WeekPeriod(2026, 52)
    assert WeekPeriod.parse("2026w05") == WeekPeriod(2026, 5)
    assert WeekPeriod.parse(None).key == WeekPeriod.current().key
    with pytest.raises(ValueError):
        WeekPeriod.parse("2026-13")
    with pytest.raises(ValueError):
        WeekPeriod(2026, 54)


def test_week_bounds_are_local_midnights_in_utc() -> None:
    from hb_core.time import WeekPeriod

    start, end = WeekPeriod(2026, 52).bounds_utc("Asia/Jakarta")
    # Monday 21 Dec 2026 00:00 Jakarta (UTC+7) to Monday 28 Dec 00:00 Jakarta.
    assert start == datetime(2026, 12, 20, 17, 0, tzinfo=UTC)
    assert end == datetime(2026, 12, 27, 17, 0, tzinfo=UTC)
    week = WeekPeriod(2026, 52)
    assert week.contains(datetime(2026, 12, 21, 10, 0, tzinfo=UTC), "Asia/Jakarta")
    assert not week.contains(
        datetime(2026, 12, 27, 17, 0, tzinfo=UTC), "Asia/Jakarta"
    )  # Monday 00:00


# --------------------------------------------------------------------------- month references


def test_month_reference_accepts_numbers_and_indonesian_names() -> None:
    from hb_core.time import parse_month_reference

    assert parse_month_reference("2026-10") == MonthPeriod(2026, 10)
    assert parse_month_reference("2026/03") == MonthPeriod(2026, 3)
    now = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)
    assert parse_month_reference("oktober", now=now) == MonthPeriod(2026, 10)
    assert parse_month_reference("okt", now=now) == MonthPeriod(2026, 10)
    assert parse_month_reference("oktober 2025", now=now) == MonthPeriod(2025, 10)
    assert parse_month_reference("bulan desember", now=now) == MonthPeriod(2026, 12)
    # a month still in the future means last year's
    assert parse_month_reference("desember", now=datetime(2026, 8, 1, tzinfo=UTC)) == MonthPeriod(
        2025, 12
    )
    assert parse_month_reference("bensin") is None
    assert parse_month_reference("") is None


# --------------------------------------------------------------------------- YearPeriod


def test_year_period_basics() -> None:
    from hb_core.time import YearPeriod

    year = YearPeriod.parse("2026")
    assert year.year == 2026 and year.key == "2026" and year.label == "Tahun 2026"
    assert year.short_label == "2026"
    assert year.first_day() == date(2026, 1, 1) and year.last_day() == date(2026, 12, 31)
    assert year.previous() == YearPeriod(2025) and year.next() == YearPeriod(2027)
    assert len(year.months()) == 12 and year.months()[0] == MonthPeriod(2026, 1)
    assert YearPeriod.parse(None).year == YearPeriod.current().year
    with pytest.raises(ValueError):
        YearPeriod.parse("26")
    with pytest.raises(ValueError):
        YearPeriod.parse("abcd")


def test_year_bounds_are_local_new_year_midnights_in_utc() -> None:
    from hb_core.time import YearPeriod

    start, end = YearPeriod(2026).bounds_utc("Asia/Jakarta")
    assert start == datetime(2025, 12, 31, 17, 0, tzinfo=UTC)
    assert end == datetime(2026, 12, 31, 17, 0, tzinfo=UTC)
    assert YearPeriod(2026).contains(datetime(2026, 6, 1, tzinfo=UTC), "Asia/Jakarta")
