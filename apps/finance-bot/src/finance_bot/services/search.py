"""/cari: search transactions by text, an amount comparison, and a month.

The query is parsed deterministically ("oktober makan >50rb"): words are matched against
merchant, note and category name; ``>500rb`` / ``>=500rb`` / ``<100rb`` / ``<=100rb`` compare the
amount; a month ("oktober", "okt 2026", "2026-10") limits the window. Everything can be combined.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import (
    DEFAULT_TIMEZONE,
    AmountParseError,
    MonthPeriod,
    format_amount,
    human_date,
    parse_amount,
    parse_month_reference,
    to_local,
)
from hb_db.models import Household
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.views import TransactionView

#: How many results are listed; the total covers every match.
DEFAULT_LIMIT = 15

_AMOUNT_FILTER_RE = re.compile(r"^(>=|<=|>|<)(.*)$")
_YEAR_RE = re.compile(r"^\d{4}$")


class SearchError(Exception):
    """A query problem the user can fix, with a message meant for them."""


@dataclass(frozen=True, slots=True)
class SearchQuery:
    text: str | None = None
    min_amount: int | None = None
    max_amount: int | None = None
    period: MonthPeriod | None = None

    @property
    def is_empty(self) -> bool:
        return (
            not self.text
            and self.min_amount is None
            and self.max_amount is None
            and self.period is None
        )


def _threshold(op: str, raw: str, *, currency: str) -> tuple[str, int | None]:
    """Turn ``>500rb`` into the inclusive column bound the repository compares against."""
    try:
        value = parse_amount(raw, currency=currency)
    except AmountParseError as exc:
        raise SearchError(
            "Nominal setelah tanda pembanding belum bisa kubaca. Contoh: <code>&gt;500rb</code>"
        ) from exc
    if value <= 0:
        raise SearchError("Nominalnya harus lebih dari nol.")
    if op == ">":
        return "min", value + 1
    if op == ">=":
        return "min", value
    if op == "<":
        return "max", value - 1
    return "max", value


def parse_search_query(
    args: str,
    *,
    currency: str = "IDR",
    now: datetime | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> SearchQuery:
    tokens = args.split()
    words: list[str] = []
    min_amount: int | None = None
    max_amount: int | None = None
    period: MonthPeriod | None = None

    index = 0
    while index < len(tokens):
        token = tokens[index]
        match = _AMOUNT_FILTER_RE.match(token)
        if match is not None:
            op, rest = match.groups()
            if not rest and index + 1 < len(tokens):
                index += 1
                rest = tokens[index]
            if not rest:
                raise SearchError("Contoh: <code>/cari &gt;500rb</code>")
            side, bound = _threshold(op, rest, currency=currency)
            if bound is not None:
                if side == "min":
                    min_amount = bound if min_amount is None else max(min_amount, bound)
                else:
                    max_amount = bound if max_amount is None else min(max_amount, bound)
            index += 1
            continue

        if period is None and not words:
            candidate = None
            consumed = 1
            if (
                index + 1 < len(tokens)
                and _YEAR_RE.match(tokens[index + 1])
                and parse_month_reference(f"{token} {tokens[index + 1]}", now=now, tz_name=tz_name)
                is not None
            ):
                candidate = parse_month_reference(
                    f"{token} {tokens[index + 1]}", now=now, tz_name=tz_name
                )
                consumed = 2
            else:
                candidate = parse_month_reference(token, now=now, tz_name=tz_name)
            if candidate is not None:
                period = candidate
                index += consumed
                continue

        words.append(token)
        index += 1

    return SearchQuery(
        text=" ".join(words).strip() or None,
        min_amount=min_amount,
        max_amount=max_amount,
        period=period,
    )


async def run_search(
    session: AsyncSession,
    household: Household,
    query: SearchQuery,
    *,
    limit: int = DEFAULT_LIMIT,
) -> tuple[list[TransactionView], int, int]:
    """Returns ``(newest rows, total amount of all matches, count of all matches)``."""
    start = end = None
    if query.period is not None:
        start, end = query.period.bounds_utc(household.timezone)
    rows, total_minor, count = await transactions_repo.search_transactions(
        session,
        household.id,
        text=query.text,
        min_amount=query.min_amount,
        max_amount=query.max_amount,
        start=start,
        end=end,
        limit=limit,
    )
    views = [await transactions_repo.to_view(session, transaction) for transaction in rows]
    return views, total_minor, count


def render_search(
    views: list[TransactionView],
    *,
    total_minor: int,
    count: int,
    raw_query: str,
    household: Household,
    limit: int = DEFAULT_LIMIT,
) -> str:
    from html import escape

    lines = [
        "🔍 <b>Hasil pencarian</b>",
        f"<i>{escape(raw_query)}</i>",
        "",
    ]
    for view in views:
        day = human_date(to_local(view.occurred_at, household.timezone))
        lines.append(
            f"{view.category_icon} {day} · {format_amount(view.amount_minor, view.currency)}"
            f" · {escape(view.merchant or view.category_name)} · {escape(view.member_name)}"
        )
    lines.append("")
    if count > len(views):
        lines.append(f"Menampilkan {len(views)} terbaru dari {count} yang cocok.")
    lines.append(
        f"Total {count} transaksi: <b>{format_amount(total_minor, household.currency)}</b>"
    )
    lines.append("<i>Ketuk salah satu untuk mengoreksi.</i>")
    return "\n".join(lines)
