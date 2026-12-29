"""Year in review: the whole year in one message, with a bar chart of spend per month."""

from __future__ import annotations

import json
from dataclasses import dataclass
from html import escape
from urllib.parse import quote

from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import MonthPeriod, YearPeriod, format_amount, human_date, to_local
from hb_db.models import Household
from hb_db.repositories import transactions as tx_repo
from hb_db.repositories.views import (
    CategoryTotal,
    MemberTotal,
    MerchantTotal,
    MonthSummary,
    TransactionView,
)

TOP_CATEGORIES = 5
TOP_MERCHANTS = 5
_MONTH_SHORT = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")


@dataclass(slots=True)
class YearlyData:
    household: Household
    year: YearPeriod
    summary: MonthSummary
    previous: MonthSummary
    monthly: list[MonthSummary]
    categories: list[CategoryTotal]
    merchants: list[MerchantTotal]
    members: list[MemberTotal]
    largest: TransactionView | None

    @property
    def biggest_month(self) -> MonthSummary | None:
        months = [m for m in self.monthly if m.count > 0]
        return max(months, key=lambda m: m.expense_minor) if months else None

    @property
    def quietest_month(self) -> MonthSummary | None:
        months = [m for m in self.monthly if m.count > 0]
        return min(months, key=lambda m: m.expense_minor) if months else None


async def build_yearly(session: AsyncSession, household: Household, year: YearPeriod) -> YearlyData:
    tz_name = household.timezone
    summary = await tx_repo.summary(session, household.id, year, tz_name=tz_name)
    previous = await tx_repo.summary(session, household.id, year.previous(), tz_name=tz_name)
    monthly = [
        await tx_repo.summary(session, household.id, month, tz_name=tz_name)
        for month in year.months()
    ]
    categories = (await tx_repo.category_totals(session, household.id, year, tz_name=tz_name))[
        :TOP_CATEGORIES
    ]
    merchants = await tx_repo.merchant_totals(
        session, household.id, year, limit=TOP_MERCHANTS, tz_name=tz_name
    )
    members = await tx_repo.member_totals(session, household.id, year, tz_name=tz_name)
    start, end = year.bounds_utc(tz_name)
    biggest_tx = await tx_repo.largest_expense(session, household.id, start=start, end=end)
    largest = await tx_repo.to_view(session, biggest_tx) if biggest_tx is not None else None
    return YearlyData(
        household=household,
        year=year,
        summary=summary,
        previous=previous,
        monthly=monthly,
        categories=categories,
        merchants=merchants,
        members=members,
        largest=largest,
    )


def render_yearly(data: YearlyData) -> str:
    household = data.household
    currency = household.currency
    summary = data.summary
    lines = [
        f"🎉 <b>Rekap tahunan {data.year.year}</b>",
        f"<i>{escape(household.name)}</i>",
        "",
        f"💸 Pengeluaran: <b>{format_amount(summary.expense_minor, currency)}</b>"
        f" · {summary.count} transaksi",
    ]
    if summary.income_minor:
        lines.append(f"💰 Pemasukan: {format_amount(summary.income_minor, currency)}")

    previous = data.previous
    if previous.expense_minor > 0:
        delta = int(summary.expense_minor) - int(previous.expense_minor)
        if delta > 0:
            share = delta / previous.expense_minor
            lines.append(
                f"   ▲ {share:.0%} lebih besar dari {data.year.previous().label} "
                f"({format_amount(previous.expense_minor, currency)})"
            )
        elif delta < 0:
            share = abs(delta) / previous.expense_minor
            lines.append(
                f"   ▼ {share:.0%} lebih kecil dari {data.year.previous().label} "
                f"({format_amount(previous.expense_minor, currency)})"
            )
        else:
            lines.append(f"   sama dengan {data.year.previous().label}")

    if summary.count == 0:
        lines += ["", "Belum ada catatan di tahun ini."]
        return "\n".join(lines)

    if data.categories:
        lines += ["", "<b>Kategori teratas</b>"]
        for category in data.categories:
            share = category.total_minor / summary.expense_minor if summary.expense_minor else 0.0
            lines.append(
                f"{category.icon} {category.name} · "
                f"{format_amount(category.total_minor, currency)} ({share:.0%})"
            )

    if data.merchants:
        lines += ["", "<b>Toko teratas</b>"]
        for merchant in data.merchants:
            lines.append(
                f"🏪 {escape(merchant.merchant)} · "
                f"{format_amount(merchant.total_minor, currency)} ({merchant.count}×)"
            )

    if data.members:
        lines += ["", "<b>Per anggota</b>"]
        for member in data.members:
            lines.append(
                f"👤 {escape(member.name)} · {format_amount(member.total_minor, currency)}"
            )

    biggest = data.biggest_month
    quietest = data.quietest_month
    if biggest is not None and quietest is not None:
        lines += ["", "<b>Bulan-bulan</b>"]
        lines.append(
            f"📈 Terbesar: {MonthPeriod.parse(biggest.period).label} · "
            f"{format_amount(biggest.expense_minor, currency)}"
        )
        lines.append(
            f"🌙 Paling tenang: {MonthPeriod.parse(quietest.period).label} · "
            f"{format_amount(quietest.expense_minor, currency)}"
        )

    if data.largest is not None:
        day = human_date(to_local(data.largest.occurred_at, household.timezone))
        lines += [
            "",
            f"🧾 Pengeluaran terbesar: "
            f"{format_amount(data.largest.amount_minor, currency)} · "
            f"{escape(data.largest.merchant or data.largest.category_name)} · {day}",
        ]
    return "\n".join(lines)


def chart_config(data: YearlyData) -> dict[str, object]:
    return {
        "type": "bar",
        "data": {
            "labels": list(_MONTH_SHORT),
            "datasets": [
                {
                    "label": f"Pengeluaran {data.year.year}",
                    "data": [int(month.expense_minor) for month in data.monthly],
                    "backgroundColor": "#e4572e",
                    "borderRadius": 4,
                }
            ],
        },
        "options": {
            "plugins": {
                "legend": {"display": False},
                "title": {
                    "display": True,
                    "text": f"Pengeluaran per bulan {data.year.year}",
                    "fontSize": 15,
                },
            },
            "scales": {"y": {"beginAtZero": True}},
        },
    }


def chart_url(data: YearlyData, base_url: str) -> str | None:
    if data.summary.expense_minor <= 0:
        return None
    config = json.dumps(chart_config(data), separators=(",", ":"))
    if len(config) > 12_000:
        return None
    return f"{base_url}?c={quote(config, safe='')}&w=620&h=420&bkg=white&f=png"
