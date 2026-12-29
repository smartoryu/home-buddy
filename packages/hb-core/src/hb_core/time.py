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
from typing import Protocol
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

#: Month names as people actually type them: full, three letters, and the common misspellings.
_MONTH_INDEX: dict[str, int] = {}
for _index, _name in enumerate(_MONTHS_ID, start=1):
    _MONTH_INDEX[_name.lower()] = _index
    _MONTH_INDEX[_name.lower()[:3]] = _index
_MONTH_INDEX.update({"agt": 8, "ags": 8, "agu": 8, "nop": 11, "peb": 2, "des": 12})
_MONTH_INDEX["okt"] = 10

_SPOKEN_PREFIX_RE = re.compile(r"^(?:tanggal|tgl\.?)\s+", re.IGNORECASE)
_NUMERIC_DATE_RE = re.compile(r"^(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?$")
_NAMED_DATE_RE = re.compile(r"^(\d{1,2})\s+([A-Za-z]+)(?:\s+(\d{2,4}))?$")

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


@dataclass(frozen=True, slots=True, order=True)
class WeekPeriod:
    """An ISO week (Monday to Sunday), independent of timezone until it is resolved.

    The same shape as :class:`MonthPeriod` (``bounds_utc`` and friends), so the ledger queries
    that take a month accept a week without changes.
    """

    year: int  # ISO year — the week containing 1 January may belong to the previous one
    week: int  # ISO week number, 1..53

    def __post_init__(self) -> None:
        if not 1900 <= self.year <= 2200:
            raise ValueError(f"year out of range: {self.year}")
        try:
            date.fromisocalendar(self.year, self.week, 1)
        except ValueError as exc:
            raise ValueError(f"invalid ISO week: {self.year}-W{self.week}") from exc

    @classmethod
    def from_date(cls, value: date) -> WeekPeriod:
        iso = value.isocalendar()
        return cls(iso[0], iso[1])

    @classmethod
    def current(cls, tz_name: str = DEFAULT_TIMEZONE) -> WeekPeriod:
        return cls.from_date(datetime.now(tz(tz_name)).date())

    @classmethod
    def parse(cls, text: str | None, *, tz_name: str = DEFAULT_TIMEZONE) -> WeekPeriod:
        """Accept ``2026-W52``, ``2026W52`` or nothing (meaning "the current week")."""
        if text is None or not text.strip():
            return cls.current(tz_name)
        match = re.match(r"^(\d{4})-?W(\d{1,2})$", text.strip(), re.IGNORECASE)
        if match is None:
            raise ValueError(f"expected YYYY-Www, got {text!r}")
        return cls(int(match[1]), int(match[2]))

    @property
    def key(self) -> str:
        """``2026-W52`` — the form stored in ``report_deliveries.period`` as ``week:2026-W52``."""
        return f"{self.year:04d}-W{self.week:02d}"

    @property
    def label(self) -> str:
        return f"Minggu {self.week}, {self.year}"

    @property
    def short_label(self) -> str:
        first, last = self.first_day(), self.last_day()
        if first.year != last.year:
            return (
                f"{first.day} {_MONTHS_ID[first.month - 1][:3]} {first.year} – "
                f"{last.day} {_MONTHS_ID[last.month - 1][:3]} {last.year}"
            )
        if first.month == last.month:
            span = f"{first.day}–{last.day} {_MONTHS_ID[last.month - 1][:3]}"
        else:
            span = (
                f"{first.day} {_MONTHS_ID[first.month - 1][:3]} – "
                f"{last.day} {_MONTHS_ID[last.month - 1][:3]}"
            )
        return f"{span} {self.year}"

    def first_day(self) -> date:
        return date.fromisocalendar(self.year, self.week, 1)

    def last_day(self) -> date:
        return self.first_day() + timedelta(days=6)

    def next(self) -> WeekPeriod:
        return WeekPeriod.from_date(self.last_day() + timedelta(days=1))

    def previous(self) -> WeekPeriod:
        return WeekPeriod.from_date(self.first_day() - timedelta(days=1))

    def shift(self, weeks: int) -> WeekPeriod:
        return WeekPeriod.from_date(self.first_day() + timedelta(weeks=weeks))

    def start(self, tz_name: str = DEFAULT_TIMEZONE) -> datetime:
        return datetime.combine(self.first_day(), time.min, tzinfo=tz(tz_name))

    def end(self, tz_name: str = DEFAULT_TIMEZONE) -> datetime:
        """Exclusive end: the Monday after this week."""
        return datetime.combine(self.last_day() + timedelta(days=1), time.min, tzinfo=tz(tz_name))

    def bounds_utc(self, tz_name: str = DEFAULT_TIMEZONE) -> tuple[datetime, datetime]:
        return self.start(tz_name).astimezone(UTC), self.end(tz_name).astimezone(UTC)

    def contains(self, moment: datetime, tz_name: str = DEFAULT_TIMEZONE) -> bool:
        local = moment.astimezone(tz(tz_name))
        return self.start(tz_name) <= local < self.end(tz_name)

    def __str__(self) -> str:
        return self.key


@dataclass(frozen=True, slots=True, order=True)
class YearPeriod:
    """A calendar year, independent of timezone until it is resolved."""

    year: int

    def __post_init__(self) -> None:
        if not 1900 <= self.year <= 2200:
            raise ValueError(f"year out of range: {self.year}")

    @classmethod
    def from_date(cls, value: date) -> YearPeriod:
        return cls(value.year)

    @classmethod
    def current(cls, tz_name: str = DEFAULT_TIMEZONE) -> YearPeriod:
        return cls.from_date(datetime.now(tz(tz_name)).date())

    @classmethod
    def parse(cls, text: str | None, *, tz_name: str = DEFAULT_TIMEZONE) -> YearPeriod:
        """Accept ``2026`` or nothing (meaning "the current year")."""
        if text is None or not text.strip():
            return cls.current(tz_name)
        raw = text.strip()
        if not re.fullmatch(r"\d{4}", raw):
            raise ValueError(f"expected YYYY, got {text!r}")
        return cls(int(raw))

    @property
    def key(self) -> str:
        """``2026`` — used as ``year:2026`` in report_deliveries."""
        return f"{self.year:04d}"

    @property
    def label(self) -> str:
        return f"Tahun {self.year}"

    @property
    def short_label(self) -> str:
        return str(self.year)

    def first_day(self) -> date:
        return date(self.year, 1, 1)

    def last_day(self) -> date:
        return date(self.year, 12, 31)

    def next(self) -> YearPeriod:
        return YearPeriod(self.year + 1)

    def previous(self) -> YearPeriod:
        return YearPeriod(self.year - 1)

    def start(self, tz_name: str = DEFAULT_TIMEZONE) -> datetime:
        return datetime.combine(self.first_day(), time.min, tzinfo=tz(tz_name))

    def end(self, tz_name: str = DEFAULT_TIMEZONE) -> datetime:
        return datetime.combine(self.next().first_day(), time.min, tzinfo=tz(tz_name))

    def bounds_utc(self, tz_name: str = DEFAULT_TIMEZONE) -> tuple[datetime, datetime]:
        return self.start(tz_name).astimezone(UTC), self.end(tz_name).astimezone(UTC)

    def contains(self, moment: datetime, tz_name: str = DEFAULT_TIMEZONE) -> bool:
        local = moment.astimezone(tz(tz_name))
        return self.start(tz_name) <= local < self.end(tz_name)

    def months(self) -> list[MonthPeriod]:
        return [MonthPeriod(self.year, month) for month in range(1, 13)]

    def __str__(self) -> str:
        return self.key


class PeriodLike(Protocol):
    """What every reporting window has in common — a :class:`MonthPeriod`, a :class:`WeekPeriod`.

    The ledger aggregations ask only for the key (for storage) and the UTC bounds.
    """

    @property
    def key(self) -> str: ...

    def bounds_utc(self, tz_name: str = DEFAULT_TIMEZONE) -> tuple[datetime, datetime]: ...


def parse_month_reference(
    text: str, *, now: datetime | None = None, tz_name: str = DEFAULT_TIMEZONE
) -> MonthPeriod | None:
    """A month as people type it in a search: ``2026-10``, ``oktober``, ``okt 2026``, ``okt``.

    A bare month name means the most recent such month that is not in the future, so
    "desember" read in August 2026 is December 2025. Returns ``None`` when it is not a month.
    """
    raw = " ".join(text.split()).strip().lower()
    if not raw:
        return None
    match = re.match(r"^(?:bulan\s+)?([a-z]+)(?:\s+(\d{4}))?$", raw)
    if match is not None and match.group(1) in _MONTH_INDEX:
        month = _MONTH_INDEX[match.group(1)]
        year_text = match.group(2)
        today = to_local(now or utcnow(), tz_name).date()
        if year_text is not None:
            return MonthPeriod(int(year_text), month)
        year = today.year
        if month > today.month:
            year -= 1
        return MonthPeriod(year, month)
    try:
        return MonthPeriod.parse(raw)
    except ValueError:
        return None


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


def _infer_year(day: int, month: int, today: date) -> date:
    """A bare day+month means the most recent occurrence that is not far ahead."""
    candidate = date(today.year, month, day)
    if candidate > today + timedelta(days=31):
        candidate = date(today.year - 1, month, day)
    return candidate


def parse_spoken_date(
    text: str, *, now: datetime | None = None, tz_name: str = DEFAULT_TIMEZONE
) -> date | None:
    """Parse a date the way someone types a heading in a chat message.

    ``26 Oktober`` · ``26 Okt`` · ``26 Oktober 2026`` · ``Tanggal 26 Oktober`` · ``26/10`` ·
    ``26-10-2025``. Returns ``None`` when the line is not a date at all, so the caller can decide
    to treat it as an ordinary sentence instead.

    >>> parse_spoken_date("26 Oktober", now=datetime(2026, 10, 27, tzinfo=...))  # doctest: +SKIP
    datetime.date(2026, 10, 26)
    """
    raw = _SPOKEN_PREFIX_RE.sub("", text.strip()).strip()
    if not raw:
        return None

    today = (now or datetime.now(tz(tz_name))).astimezone(tz(tz_name)).date()

    numeric = _NUMERIC_DATE_RE.match(raw)
    if numeric is not None:
        day, month = int(numeric.group(1)), int(numeric.group(2))
        if not (1 <= day <= 31 and 1 <= month <= 12):
            return None
        raw_year = numeric.group(3)
        if raw_year is not None:
            year = int(raw_year)
            return date(year + 2000 if year < 100 else year, month, day)
        try:
            return _infer_year(day, month, today)
        except ValueError:
            return None

    named = _NAMED_DATE_RE.match(raw)
    if named is None:
        return None

    day = int(named.group(1))
    month_number = _MONTH_INDEX.get(named.group(2).lower())
    if month_number is None or not 1 <= day <= 31:
        return None
    raw_year = named.group(3)
    try:
        if raw_year is not None:
            year = int(raw_year)
            return date(year + 2000 if year < 100 else year, month_number, day)
        return _infer_year(day, month_number, today)
    except ValueError:
        return None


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
