"""Weekly summary: last week's spending, the week before, and anything that jumped out.

The unusual-spending note compares each category with its own average over the four weeks before:
a category is flagged when last week was at least 2× that average **and** at least Rp 100.000
more, so small categories don't produce noise. At most three flags, biggest overspend first.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import MonthPeriod, WeekPeriod, format_amount
from hb_db.models import Household
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.views import BudgetStatus, CategoryTotal, MemberTotal, MonthSummary

#: A category is unusual when it is at least this many times its four-week average...
SPIKE_RATIO = 2.0
#: ...and at least this much more in absolute terms (Rp 100.000 in minor units).
SPIKE_EXTRA_MINOR = 100_000
SPIKE_MAX = 3
LOOKBACK_WEEKS = 4
TOP_CATEGORIES = 3
#: Budgets at or above this share of their limit are listed.
BUDGET_WARN_SHARE = 0.8


@dataclass(frozen=True, slots=True)
class SpendSpike:
    slug: str
    name: str
    icon: str
    total_minor: int
    average_minor: int
    #: ``None`` when nothing was spent in this category in the four weeks before.
    ratio: float | None


@dataclass(slots=True)
class WeeklyData:
    household: Household
    week: WeekPeriod
    summary: MonthSummary
    previous: MonthSummary
    categories: list[CategoryTotal]
    members: list[MemberTotal]
    budgets: list[BudgetStatus] = field(default_factory=list)
    spikes: list[SpendSpike] = field(default_factory=list)


def find_spikes(
    current: list[CategoryTotal], history: list[list[CategoryTotal]]
) -> list[SpendSpike]:
    """Categories whose last week is dramatically above their four-week average."""
    weeks = len(history)
    spikes: list[SpendSpike] = []
    for category in current:
        past = [
            next(
                (row.total_minor for row in week if row.category_id == category.category_id),
                0,
            )
            for week in history
        ]
        average = sum(past) / weeks if weeks else 0.0
        if category.total_minor < SPIKE_RATIO * average:
            continue
        if category.total_minor - average < SPIKE_EXTRA_MINOR:
            continue
        ratio = category.total_minor / average if average > 0 else None
        spikes.append(
            SpendSpike(
                slug=category.slug,
                name=category.name,
                icon=category.icon,
                total_minor=category.total_minor,
                average_minor=round(average),
                ratio=ratio,
            )
        )
    spikes.sort(key=lambda spike: spike.total_minor - spike.average_minor, reverse=True)
    return spikes[:SPIKE_MAX]


async def build_weekly(
    session: AsyncSession,
    household: Household,
    week: WeekPeriod,
    *,
    month: MonthPeriod | None = None,
) -> WeeklyData:
    tz_name = household.timezone
    summary = await transactions_repo.summary(session, household.id, week, tz_name=tz_name)
    previous = await transactions_repo.summary(
        session, household.id, week.previous(), tz_name=tz_name
    )
    categories = await transactions_repo.category_totals(
        session, household.id, week, tz_name=tz_name
    )
    members = await transactions_repo.member_totals(session, household.id, week, tz_name=tz_name)
    history = [
        await transactions_repo.category_totals(
            session, household.id, week.shift(-offset), tz_name=tz_name
        )
        for offset in range(1, LOOKBACK_WEEKS + 1)
    ]
    current_month = month or MonthPeriod.current(tz_name)
    budgets = [
        budget
        for budget in await transactions_repo.budget_status(
            session, household.id, current_month, tz_name=tz_name
        )
        if budget.share >= BUDGET_WARN_SHARE
    ]
    return WeeklyData(
        household=household,
        week=week,
        summary=summary,
        previous=previous,
        categories=categories,
        members=members,
        budgets=budgets,
        spikes=find_spikes(categories, history),
    )


def render_weekly(data: WeeklyData) -> str:
    household = data.household
    currency = household.currency
    summary = data.summary
    previous = data.previous
    lines = [
        "📊 <b>Ringkasan minggu lalu</b>",
        f"<i>{data.week.label} · {data.week.short_label} · {household.name}</i>",
        "",
        f"💸 Pengeluaran: <b>{format_amount(summary.expense_minor, currency)}</b>"
        f" · {summary.count} transaksi",
    ]

    delta = int(summary.expense_minor) - int(previous.expense_minor)
    if previous.expense_minor == 0:
        lines.append("   belum ada pembanding minggu sebelumnya")
    elif delta > 0:
        share = delta / previous.expense_minor
        lines.append(
            f"   ▲ {share:.0%} lebih besar dari minggu sebelumnya "
            f"({format_amount(previous.expense_minor, currency)})"
        )
    elif delta < 0:
        share = abs(delta) / previous.expense_minor
        lines.append(
            f"   ▼ {share:.0%} lebih kecil dari minggu sebelumnya "
            f"({format_amount(previous.expense_minor, currency)})"
        )
    else:
        lines.append("   sama dengan minggu sebelumnya")

    top = data.categories[:TOP_CATEGORIES]
    if top:
        lines += ["", "<b>Kategori teratas</b>"]
        for category in top:
            share = category.total_minor / summary.expense_minor if summary.expense_minor else 0.0
            lines.append(
                f"{category.icon} {category.name} · "
                f"{format_amount(category.total_minor, currency)} ({share:.0%})"
            )

    if data.members:
        lines += ["", "<b>Per anggota</b>"]
        for member in data.members:
            lines.append(f"👤 {member.name} · {format_amount(member.total_minor, currency)}")

    if data.budgets:
        lines += ["", "<b>Anggaran bulan ini</b>"]
        for budget in data.budgets:
            flag = "🔴" if budget.over_budget else "⚠️"
            lines.append(
                f"{flag} {budget.icon} {budget.name}: {budget.share:.0%} dari "
                f"{format_amount(budget.limit_minor, currency)}"
            )

    if data.spikes:
        lines += ["", "<b>⚠️ Lonjakan minggu ini</b>"]
        for spike in data.spikes:
            if spike.ratio is None:
                detail = "baru minggu ini"
            else:
                detail = f"±{spike.ratio:.1f}× rata-rata 4 minggu terakhir"
            lines.append(
                f"{spike.icon} {spike.name}: {format_amount(spike.total_minor, currency)} — "
                f"{detail}"
            )
    return "\n".join(lines)
