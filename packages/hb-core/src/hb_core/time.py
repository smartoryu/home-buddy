"""Time: everything the ledger and the reports need, in the household's timezone.

Reports are "per Jakarta month", so month boundaries must be resolved in the household timezone
and then compared against ``timestamptz`` columns (UTC in the database). Doing that by hand with
``datetime.now()`` and ``replace(day=1)`` is how a report silently loses the last hours of a month.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "Asia/Jakarta"

#: Indonesian month names, for messages and report titles.
_MONTHS_ID = (
    "Januari",
    "Februari",
    "Maret",
    "April",
    "Mei",
    "Juni",
    "Juli",
    "Agustus",
    "September",
    "Oktober",
    "November",
    "Desember",
)

_MONTH_PERIOD_RE = re.compile(r"^(?P<year>\d{4})[-/](?P<month>\d{1,2})$")
_DAY_MONTH_RE = re.compile(r"^(?P<day>\d{1,2})[-/.](?P<month>\d{1,2})(?:[-/.](?P<year>\d{2,4}))?$")


def tz(name: str = DEFAULT_TIMEZONE) -> ZoneInfo:
    """Resolve a timezone name, falling back to Jakarta on anything unknown."""
    try:
        return ZoneInfo(name)
    except Exception:  # pragma: no cover - depends on the host tzdata
        return ZoneInfo(DEFAULT_TIMEZONE)


@dataclass(frozen=True, slots=True, order=True)
class MonthPeriod:
    """A calendar month, independent of timezone until it is resolved."""

    year: int
    month: int

    def __post_init__(self) -> None:
        if not 1 <= self.month <= 12:
            raise ValueError(f"month out of range: {self.month}")
        if not 1900 <= self.year <= 2200:
            raise ValueError(f"year out of range: {self.year}")

    @classmethod
    def from_date(cls, value: date) -> MonthPeriod:
        return cls(value.year, value.month)

    @classmethod
    def current(cls, tz_name: str = DEFAULT_TIMEZONE) -> MonthPeriod:
        return cls.from_date(datetime.now(tz(tz_name)).date())

    @classmethod
    def parse(cls, text: str | None, *, tz_name: str = DEFAULT_TIMEZONE) -> MonthPeriod:
        """Accept ``2026-10``, ``2026/10`` or nothing (meaning "the current month")."""
        if text is None or not text.strip():
            return cls.current(tz_name)
        match = _MONTH_PERIOD_RE.match(text.strip())
        if match is None:
            raise ValueError(f"expected YYYY-MM, got {text!r}")
        return cls(int(match["year"]), int(match["month"]))

    @property
    def key(self) -> str:
        """``2026-10`` — the form stored in ``budgets.period``."""
        return f"{self.year:04d}-{self.month:02d}"

    @property
    def label(self) -> str:
        return f"{_MONTHS_ID[self.month - 1]} {self.year}"

    @property
    def short_label(self) -> str:
        return f"{_MONTHS_ID[self.month - 1][:3]} {self.year}"

    def first_day(self) -> date:
        return date(self.year, self.month, 1)

    def last_day(self) -> date:
        return date(self.year, self.month, calendar.monthrange(self.year, self.month)[1])

    def next(self) -> MonthPeriod:
        if self.month == 12:
            return MonthPeriod(self.year + 1, 1)
        return MonthPeriod(self.year, self.month + 1)

    def previous(self) -> MonthPeriod:
        if self.month == 1:
            return MonthPeriod(self.year - 1, 12)
        return MonthPeriod(self.year, self.month - 1)

    def shift(self, months: int) -> MonthPeriod:
        index = self.year * 12 + (self.month - 1) + months
        return MonthPeriod(index // 12, index % 12 + 1)

    def start(self, tz_name: str = DEFAULT_TIMEZONE) -> datetime:
        """Inclusive start, as an aware datetime in the household timezone."""
        return datetime.combine(self.first_day(), time.min, tzinfo=tz(tz_name))

    def end(self, tz_name: str = DEFAULT_TIMEZONE) -> datetime:
        """Exclusive end (the first instant of the next month)."""
        return self.next().start(tz_name)

    def bounds_utc(self, tz_name: str = DEFAULT_TIMEZONE) -> tuple[datetime, datetime]:
        """Half-open ``[start, end)`` window converted to UTC for ``timestamptz`` queries."""
        return (
            self.start(tz_name).astimezone(UTC),
            self.end(tz_name).astimezone(UTC),
        )

    def contains(self, moment: datetime, tz_name: str = DEFAULT_TIMEZONE) -> bool:
        local = moment.astimezone(tz(tz_name))
        return self.start(tz_name) <= local < self.end(tz_name)

    def __str__(self) -> str:
        return self.key


def parse_day_month(
    text: str, *, now: datetime | None = None, tz_name: str = DEFAULT_TIMEZONE
) -> date:
    """Parse ``12/10`` or ``12-10-2026`` from a receipt or a sentence.

    A missing year means "the most recent occurrence that is not far in the future": ``12/10``
    read on 27 October 2026 is 12 October 2026, and the same text read on 3 February 2027 is
    12 October 2026 too. Up to a month of future tolerance keeps "29/10" from jumping back a
    year while still catching a December date read in October.
    """
    match = _DAY_MONTH_RE.match(text.strip())
    if match is None:
        raise ValueError(f"expected DD/MM or DD/MM/YYYY, got {text!r}")

    today = (now or datetime.now(tz(tz_name))).astimezone(tz(tz_name)).date()
    day, month = int(match["day"]), int(match["month"])
    raw_year = match["year"]
    if raw_year is not None:
        year = int(raw_year)
        if year < 100:
            year += 2000
        return date(year, month, day)

    candidate = date(today.year, month, day)
    # A receipt is rarely from the future, but "29/10" read on the 27th or a
    # post-dated bill is plausible; more than a month ahead means last year.
    if candidate > today + timedelta(days=31):
        candidate = date(today.year - 1, month, day)
    return candidate


def parse_datetime(
    text: str,
    *,
    now: datetime | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> datetime:
    """Parse a date (optionally with time) into an aware datetime in the household timezone."""
    raw = text.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=tz(tz_name))
        except ValueError:
            continue

    day = parse_day_month(raw, now=now, tz_name=tz_name)
    return datetime.combine(day, time(12, 0), tzinfo=tz(tz_name))


def to_local(moment: datetime, tz_name: str = DEFAULT_TIMEZONE) -> datetime:
    """Naive datetimes are assumed to already be local (the DB should not produce them)."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=tz(tz_name))
    return moment.astimezone(tz(tz_name))


def human_date(moment: datetime | date, tz_name: str = DEFAULT_TIMEZONE) -> str:
    """``27 Okt 2026`` — short, Indonesian, phone friendly."""
    day = moment.date() if isinstance(moment, datetime) else moment
    if isinstance(moment, datetime):
        day = to_local(moment, tz_name).date()
    return f"{day.day} {_MONTHS_ID[day.month - 1][:3]} {day.year}"


def utcnow() -> datetime:
    return datetime.now(UTC)
