"""/laporan for one category: totals, change vs last month, top stores/items, biggest entries.

The overview report answers "where did the month go"; this answers "what is inside Makan &
Minum". Stores/items come from the free-text merchant field, so they are merged ignoring case
(``Starbucks`` and ``starbucks`` are one row) and entries with no name are one "Tanpa nama" row.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from typing import Any
from urllib.parse import quote

from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.keyboards.reports import back_keyboard
from finance_bot.services import reporting
from hb_core import (
    CATEGORIES_BY_SLUG,
    DEFAULT_TIMEZONE,
    CategoryKind,
    MonthPeriod,
    format_amount,
    human_date,
    parse_month_reference,
    to_local,
)
from hb_db.models import Household
from hb_db.repositories import transactions as tx_repo
from hb_db.repositories.categories import resolve
from hb_db.repositories.views import BudgetStatus, MerchantTotal, TransactionView

#: Rows listed in the text; the chart shows up to CHART_BARS and folds the rest into "Lainnya".
TOP_ITEMS = 5
CHART_BARS = 6
BIGGEST = 3
LABEL_MAX = 26


class ReportArgError(ValueError):
    """The /laporan arguments could not be read; the message is meant for the user."""


def category_slug(text: str) -> str | None:
    """A category by slug or name (``makan``, ``Makan & Minum``, ``lain-lain``), or ``None``."""
    wanted = " ".join(text.split()).strip().lower()
    if not wanted:
        return None
    for slug, category in CATEGORIES_BY_SLUG.items():
        name = category.name.lower()
        if wanted in {slug, name, name.split()[0]}:
            return str(slug)
    return None


def _month_at(
    tokens: list[str], *, from_start: bool, now: datetime | None, tz_name: str
) -> tuple[MonthPeriod | None, int]:
    """A month from the first or last one-two tokens: ``2026-10``, ``oktober``, ``okt 2026``."""
    for width in (2, 1):
        if len(tokens) < width:
            continue
        chunk = tokens[:width] if from_start else tokens[-width:]
        found = parse_month_reference(" ".join(chunk), now=now, tz_name=tz_name)
        if found is not None:
            return found, width
    return None, 0


def parse_report_args(
    raw: str | None, *, tz_name: str = DEFAULT_TIMEZONE, now: datetime | None = None
) -> tuple[MonthPeriod, str | None]:
    """``(period, category slug or None)`` from ``/laporan`` arguments.

    ``""`` → this month; ``2026-10`` / ``oktober`` → that month; ``makan`` → this month's
    category; ``2026-10 makan``, ``oktober makan`` and ``makan oktober`` all work.
    """
    tokens = (raw or "").split()
    if not tokens:
        return MonthPeriod.current(tz_name), None

    period, used = _month_at(tokens, from_start=True, now=now, tz_name=tz_name)
    rest = tokens[used:]
    if period is None:
        period, used = _month_at(tokens, from_start=False, now=now, tz_name=tz_name)
        rest = tokens[: len(tokens) - used]

    slug: str | None = None
    if rest:
        slug = category_slug(" ".join(rest))
        if slug is None:
            raise ReportArgError(f"Kategori <b>{escape(' '.join(rest))}</b> tidak ditemukan.")
    return period or MonthPeriod.current(tz_name), slug


@dataclass(slots=True)
class CategoryReport:
    household: Household
    period: MonthPeriod
    slug: str
    name: str
    icon: str
    kind: CategoryKind
    total_minor: int
    count: int
    previous_minor: int
    #: Total spend (or income, for an income category) of the whole month: the share's denominator.
    month_total_minor: int
    merchants: list[MerchantTotal] = field(default_factory=list)
    biggest: list[TransactionView] = field(default_factory=list)
    budget: BudgetStatus | None = None

    @property
    def label(self) -> str:
        return f"{self.icon} {self.name}"

    @property
    def empty(self) -> bool:
        return self.count == 0

    @property
    def average_minor(self) -> int:
        return self.total_minor // self.count if self.count else 0


async def build_category_report(
    session: AsyncSession, household: Household, period: MonthPeriod, slug: str
) -> CategoryReport:
    tz_name = household.timezone
    category = await resolve(session, household.id, slug)
    total, count = await tx_repo.category_stats(
        session, household.id, period, category.id, tz_name=tz_name
    )
    previous, _ = await tx_repo.category_stats(
        session, household.id, period.previous(), category.id, tz_name=tz_name
    )
    month = await tx_repo.summary(session, household.id, period, tz_name=tz_name)
    month_total = (
        int(month.income_minor)
        if category.kind == CategoryKind.INCOME
        else int(month.expense_minor)
    )
    merchants = await tx_repo.category_merchant_totals(
        session, household.id, period, category.id, tz_name=tz_name
    )
    rows = await tx_repo.largest_in_category(
        session, household.id, period, category.id, limit=BIGGEST, tz_name=tz_name
    )
    biggest = [await tx_repo.to_view(session, row) for row in rows]
    budgets = await tx_repo.budget_status(session, household.id, period, tz_name=tz_name)
    budget = next((item for item in budgets if item.category_id == category.id), None)
    return CategoryReport(
        household=household,
        period=period,
        slug=category.slug,
        name=category.name,
        icon=category.icon,
        kind=category.kind,
        total_minor=total,
        count=count,
        previous_minor=previous,
        month_total_minor=month_total,
        merchants=merchants,
        biggest=biggest,
        budget=budget,
    )


def _delta_line(report: CategoryReport, currency: str) -> str:
    if report.previous_minor == 0:
        return "belum ada pembanding bulan lalu"
    delta = report.total_minor - report.previous_minor
    share = abs(delta) / report.previous_minor
    amount = format_amount(abs(delta), currency)
    if delta > 0:
        return f"▲ {share:.0%} ({amount}) lebih besar dari bulan lalu"
    if delta < 0:
        return f"▼ {share:.0%} ({amount}) lebih kecil dari bulan lalu"
    return "sama dengan bulan lalu"


def render_category_report(report: CategoryReport) -> str:
    household = report.household
    currency = household.currency
    lines = [
        f"<b>{report.label} · {report.period.label}</b>",
        f"<i>{escape(household.name)}</i>",
        "",
    ]
    if report.empty:
        lines.append(f"Belum ada transaksi {report.label} di {report.period.label}.")
        return "\n".join(lines)

    of_what = "pemasukan" if report.kind == CategoryKind.INCOME else "pengeluaran"
    share = report.total_minor / report.month_total_minor if report.month_total_minor else 0.0
    lines += [
        f"💸 Total: <b>{format_amount(report.total_minor, currency)}</b>"
        f" ({share:.0%} dari {of_what} bulan ini)",
        f"🧾 {report.count} transaksi · rata-rata {format_amount(report.average_minor, currency)}",
        f"   {_delta_line(report, currency)}",
    ]

    budget = report.budget
    if budget is not None:
        spent = format_amount(budget.spent_minor, currency)
        limit = format_amount(budget.limit_minor, currency)
        if budget.over_budget:
            over = format_amount(abs(budget.remaining_minor), currency)
            lines.append(f"🔴 Anggaran: <b>{spent} / {limit}</b> (lebih {over})")
        else:
            left = format_amount(budget.remaining_minor, currency)
            lines.append(f"🟢 Anggaran: {spent} / {limit} (sisa {left})")

    if report.merchants:
        lines += ["", "<b>Toko / barang teratas</b>"]
        for merchant in report.merchants[:TOP_ITEMS]:
            lines.append(
                f"🏪 {escape(_short(merchant.merchant, 40))} · "
                f"{format_amount(merchant.total_minor, currency)} ({merchant.count}×)"
            )
        rest = report.merchants[TOP_ITEMS:]
        if rest:
            other = sum(item.total_minor for item in rest)
            lines.append(f"… {len(rest)} lainnya · {format_amount(other, currency)}")

    if len(report.biggest) > 1:
        lines += ["", "<b>Terbesar</b>"]
        for view in report.biggest:
            day = human_date(to_local(view.occurred_at, household.timezone))
            lines.append(
                f"🧾 {format_amount(view.amount_minor, view.currency)} · "
                f"{escape(view.merchant or view.category_name)} · {day}"
            )
    return "\n".join(lines)


def chart_bars(merchants: list[MerchantTotal]) -> list[tuple[str, int]]:
    """The top bars, with everything past CHART_BARS folded into one "Lainnya" bar."""
    bars = [(_short(item.merchant), item.total_minor) for item in merchants[:CHART_BARS]]
    rest = merchants[CHART_BARS:]
    if rest:
        bars.append((f"Lainnya ({len(rest)})", sum(item.total_minor for item in rest)))
    return bars


def _short(name: str, limit: int = LABEL_MAX) -> str:
    return name if len(name) <= limit else name[: limit - 1] + "…"


def chart_config(report: CategoryReport) -> dict[str, Any]:
    bars = chart_bars(report.merchants)
    palette = reporting.PALETTE
    return {
        "type": "horizontalBar",
        "data": {
            "labels": [label for label, _ in bars],
            "datasets": [
                {
                    "data": [amount for _, amount in bars],
                    "backgroundColor": [
                        palette[index % len(palette)] for index in range(len(bars))
                    ],
                }
            ],
        },
        "options": {
            "legend": {"display": False},
            "title": {
                "display": True,
                "text": f"{report.name} · {report.period.label}",
                "fontSize": 15,
            },
            "scales": {"xAxes": [{"ticks": {"beginAtZero": True}}]},
        },
    }


def chart_url(report: CategoryReport, base_url: str) -> str | None:
    """A bar chart only makes sense with at least two stores/items to compare."""
    if len(report.merchants) < 2:
        return None
    config = json.dumps(chart_config(report), separators=(",", ":"))
    if len(config) > 12_000:
        return None
    return f"{base_url}?c={quote(config, safe='')}&w=620&h=420&bkg=white&f=png"


async def deliver_category(
    bot: reporting.BotLike,
    chat_id: int,
    *,
    household: Household,
    period: MonthPeriod,
    slug: str,
    session: AsyncSession,
    settings: object,
) -> None:
    """Text first (with a way back), then the chart when there is something to compare."""
    from aiogram.types import BufferedInputFile

    report = await build_category_report(session, household, period, slug)
    await bot.send_message(
        chat_id, render_category_report(report), reply_markup=back_keyboard(period)
    )
    base_url = str(getattr(settings, "quickchart_url", "https://quickchart.io/chart"))
    image = await reporting.fetch_chart(chart_url(report, base_url))
    if image is not None:
        await bot.send_photo(
            chat_id,
            BufferedInputFile(image, filename=f"laporan-{period.key}-{report.slug}.png"),
            caption=f"{report.label} · {period.label}",
        )
