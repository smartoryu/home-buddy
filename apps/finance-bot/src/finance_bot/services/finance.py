"""Small household finance helpers: budgets, accounts, stats and the category list."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import (
    AccountKind,
    AmountParseError,
    CategoryKind,
    MonthPeriod,
    format_amount,
    human_date,
    parse_amount,
    to_local,
    utcnow,
)
from hb_db.models import Account, Household, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import households as households_repo
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.categories import get_by_slug, list_categories
from hb_db.repositories.views import BudgetStatus, CategoryTotal

ACCOUNT_KINDS = {kind.value: kind for kind in AccountKind}
ACCOUNT_KIND_LABELS = {
    "cash": "tunai",
    "bank": "bank",
    "ewallet": "e-wallet",
    "credit": "kartu kredit",
}


class FinanceError(Exception):
    """A message meant for the user."""


# --------------------------------------------------------------------------- budgets


async def list_budgets(
    session: AsyncSession, household: Household, period: MonthPeriod
) -> list[BudgetStatus]:
    budgets: list[BudgetStatus] = await transactions_repo.budget_status(
        session, household.id, period, tz_name=household.timezone
    )
    return budgets


async def set_budget(
    session: AsyncSession,
    *,
    household: Household,
    category_slug: str,
    raw_amount: str,
    period: MonthPeriod,
) -> tuple[str, int]:
    category = await get_by_slug(session, household.id, category_slug.strip().lower())
    if category is None:
        raise FinanceError(f"Kategori <code>{category_slug}</code> tidak dikenal. Lihat /kategori.")
    try:
        limit = parse_amount(raw_amount, currency=household.currency)
    except AmountParseError as exc:
        raise FinanceError(
            "Nominalnya belum bisa kubaca. Contoh: <i>500rb</i> atau <i>500.000</i>"
        ) from exc
    if limit <= 0:
        raise FinanceError("Batas anggaran harus lebih dari nol.")

    await drafts_repo.upsert_budget(
        session,
        household_id=household.id,
        category_id=category.id,
        period=period,
        limit_minor=limit,
        currency=household.currency,
    )
    return f"{category.icon} {category.name}", limit


async def clear_budget(
    session: AsyncSession, *, household: Household, category_slug: str, period: MonthPeriod
) -> str:
    category = await get_by_slug(session, household.id, category_slug.strip().lower())
    if category is None:
        raise FinanceError(f"Kategori <code>{category_slug}</code> tidak dikenal.")
    removed = await drafts_repo.delete_budget(
        session, household_id=household.id, category_id=category.id, period=period
    )
    if not removed:
        raise FinanceError(f"Belum ada anggaran untuk {category.name} di {period.label}.")
    return f"{category.icon} {category.name}"


def render_budgets(budgets: list[BudgetStatus], period: MonthPeriod, currency: str) -> str:
    lines = [f"<b>🎯 Anggaran {period.label}</b>", ""]
    if not budgets:
        lines += [
            "Belum ada anggaran bulan ini.",
            "",
            "Contoh: <code>/anggaran makan 1,5jt</code>",
            "atau lihat kategori dulu dengan /kategori.",
        ]
        return "\n".join(lines)

    for budget in budgets:
        spent = format_amount(budget.spent_minor, currency)
        limit = format_amount(budget.limit_minor, currency)
        bar = _bar(budget.share)
        marker = "🔴" if budget.over_budget else "🟢"
        lines.append(f"{marker} {budget.icon} <b>{budget.name}</b> · {spent} / {limit}")
        lines.append(f"   {bar} {budget.share:.0%}")
    lines += [
        "",
        "Ubah: <code>/anggaran makan 2jt</code> · Hapus: <code>/anggaran hapus makan</code>",
    ]
    return "\n".join(lines)


def _bar(share: float, width: int = 10) -> str:
    filled = max(0, min(width, round(share * width)))
    return "▰" * filled + "▱" * (width - filled)


# --------------------------------------------------------------------------- accounts


async def list_accounts(session: AsyncSession, household: Household) -> list[Account]:
    accounts: list[Account] = await households_repo.list_accounts(session, household.id)
    return accounts


async def add_account(
    session: AsyncSession,
    *,
    household: Household,
    name: str,
    kind: str = "cash",
) -> Account:
    clean = " ".join(name.split())[:60]
    if len(clean) < 2:
        raise FinanceError(
            "Nama akun minimal 2 karakter. Contoh: <code>/akun tambah BCA bank</code>"
        )
    normalized = kind.strip().lower()
    if normalized not in ACCOUNT_KINDS:
        raise FinanceError("Jenis akun harus salah satu dari: tunai, bank, ewallet, kredit.")
    existing = [account.name.lower() for account in await list_accounts(session, household)]
    if clean.lower() in existing:
        raise FinanceError(f"Akun <b>{clean}</b> sudah ada.")
    return await households_repo.create_account(
        session,
        household_id=household.id,
        name=clean,
        kind=normalized,
        currency=household.currency,
    )


async def use_account(
    session: AsyncSession, *, user: User, household: Household, name: str
) -> Account:
    target = name.strip().lower()
    accounts = await list_accounts(session, household)
    for account in accounts:
        if account.name.lower() == target:
            user.default_account_id = account.id
            await session.flush()
            return account
    raise FinanceError(f"Akun <b>{name}</b> tidak ditemukan. Lihat /akun.")


async def archive_account(session: AsyncSession, *, household: Household, name: str) -> Account:
    target = name.strip().lower()
    accounts = await list_accounts(session, household)
    matches = [account for account in accounts if account.name.lower() == target]
    if not matches:
        raise FinanceError(f"Akun <b>{name}</b> tidak ditemukan.")
    if len(accounts) == 1:
        raise FinanceError(
            "Ini satu-satunya akunmu — tambahkan akun lain dulu sebelum mengarsipkan."
        )
    await households_repo.archive_account(session, matches[0])
    return matches[0]


def render_accounts(accounts: list[Account], user: User) -> str:
    lines = ["<b>💳 Akun</b>", ""]
    if not accounts:
        lines.append("Belum ada akun.")
    for index, account in enumerate(accounts, start=1):
        mark = " ← dipakai" if account.id == user.default_account_id else ""
        kind = ACCOUNT_KIND_LABELS.get(str(account.kind), str(account.kind))
        lines.append(f"{index}. <b>{account.name}</b> ({kind}){mark}")
    lines += [
        "",
        "Tambah: <code>/akun tambah BCA bank</code>\n"
        "Pakai: <code>/akun pakai BCA</code>\n"
        "Arsip: <code>/akun arsip BCA</code>",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- categories


async def category_overview(
    session: AsyncSession, household: Household, period: MonthPeriod
) -> list[tuple[str, str, CategoryTotal | None]]:
    """Every category with this month's spend, so zeros are visible too."""
    rows = await list_categories(session, household.id, kind=CategoryKind.EXPENSE)
    totals = {
        total.slug: total
        for total in await transactions_repo.category_totals(
            session, household.id, period, tz_name=household.timezone
        )
    }
    return [(row.slug, f"{row.icon} {row.name}", totals.get(row.slug)) for row in rows]


def render_categories(
    rows: list[tuple[str, str, CategoryTotal | None]], period: MonthPeriod, currency: str
) -> str:
    total = sum((item.total_minor for _, _, item in rows if item), 0)
    lines = [f"<b>🏷️ Kategori · {period.label}</b>", ""]
    for slug, label, item in rows:
        amount = format_amount(item.total_minor, currency) if item else format_amount(0, currency)
        share = f" ({item.total_minor / total:.0%})" if item and total else ""
        lines.append(f"{label} · {amount}{share}\n   <code>{slug}</code>")
    lines += ["", "Pakai slug-nya di /anggaran, misalnya <code>/anggaran makan 1,5jt</code>."]
    return "\n".join(lines)


# --------------------------------------------------------------------------- stats


@dataclass(slots=True)
class Stats:
    today_minor: int
    week_minor: int
    month_minor: int
    count: int
    average_per_day: int
    top_category: CategoryTotal | None
    days_left: int


async def stats(
    session: AsyncSession, household: Household, *, now: datetime | None = None
) -> Stats:
    moment = now or utcnow()
    local = to_local(moment, household.timezone)
    period = MonthPeriod.from_date(local.date())

    month_totals = await transactions_repo.category_totals(
        session, household.id, period, tz_name=household.timezone
    )
    summary = await transactions_repo.summary(
        session, household.id, period, tz_name=household.timezone
    )

    today_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=local.weekday())

    today_minor = await transactions_repo.sum_expenses_between(
        session,
        household.id,
        start=today_start,
        end=today_start + timedelta(days=1),
    )
    week_minor = await transactions_repo.sum_expenses_between(
        session, household.id, start=week_start, end=week_start + timedelta(days=7)
    )

    days_elapsed = max(1, local.day)
    days_in_month = period.last_day().day
    return Stats(
        today_minor=today_minor,
        week_minor=week_minor,
        month_minor=int(summary.expense_minor),
        count=int(summary.count),
        average_per_day=int(summary.expense_minor) // days_elapsed,
        top_category=month_totals[0] if month_totals else None,
        days_left=max(0, days_in_month - local.day),
    )


def render_stats(data: Stats, household: Household, period: MonthPeriod) -> str:
    currency = household.currency
    lines = [
        f"<b>📈 Ringkasan {period.label}</b>",
        "",
        f"Bulan ini: <b>{format_amount(data.month_minor, currency)}</b> ({data.count} transaksi)",
        f"Rata-rata: {format_amount(data.average_per_day, currency)}/hari"
        f" · sisa {data.days_left} hari",
        f"Hari ini: {format_amount(data.today_minor, currency)}"
        f" · minggu ini: {format_amount(data.week_minor, currency)}",
    ]
    if data.top_category is not None:
        lines.append(
            f"Paling besar: {data.top_category.label} "
            f"({format_amount(data.top_category.total_minor, currency)})"
        )
    lines += ["", f"<i>Angka per {human_date(to_local(utcnow(), household.timezone))}</i>"]
    return "\n".join(lines)
