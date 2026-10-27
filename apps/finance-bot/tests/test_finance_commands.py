"""Budgets, accounts, categories and stats."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.services import finance
from hb_core import MonthPeriod, TransactionSource
from hb_db.models import Account, Household, User
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.categories import resolve

JAKARTA = ZoneInfo("Asia/Jakarta")
PERIOD = MonthPeriod(2026, 10)
NOW = datetime(2026, 10, 21, 15, 0, tzinfo=JAKARTA)  # a Wednesday


async def add(
    session: AsyncSession,
    household: Household,
    user: User,
    account: Account,
    *,
    amount: int,
    when: datetime,
    category: str = "makan",
    merchant: str | None = "Warung",
) -> None:
    row = await resolve(session, household.id, category)
    await transactions_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=user.id,
        account_id=account.id,
        category_id=row.id,
        amount_minor=amount,
        currency="IDR",
        occurred_at=when,
        merchant=merchant,
        source=TransactionSource.TEXT,
    )


async def test_set_and_list_budget(session: AsyncSession, household: Household) -> None:
    label, limit = await finance.set_budget(
        session, household=household, category_slug="makan", raw_amount="1,5jt", period=PERIOD
    )
    assert label == "🍜 Makan & Minum"
    assert limit == 1_500_000

    budgets = await finance.list_budgets(session, household, PERIOD)
    assert len(budgets) == 1
    assert budgets[0].limit_minor == 1_500_000
    assert budgets[0].spent_minor == 0


async def test_budget_rejects_unknown_category_and_amount(
    session: AsyncSession, household: Household
) -> None:
    with pytest.raises(finance.FinanceError, match="tidak dikenal"):
        await finance.set_budget(
            session, household=household, category_slug="kopi", raw_amount="100rb", period=PERIOD
        )
    with pytest.raises(finance.FinanceError, match="belum bisa kubaca"):
        await finance.set_budget(
            session, household=household, category_slug="makan", raw_amount="banyak", period=PERIOD
        )
    with pytest.raises(finance.FinanceError, match="lebih dari nol"):
        await finance.set_budget(
            session, household=household, category_slug="makan", raw_amount="0", period=PERIOD
        )


async def test_clear_budget(session: AsyncSession, household: Household) -> None:
    await finance.set_budget(
        session, household=household, category_slug="makan", raw_amount="500rb", period=PERIOD
    )
    label = await finance.clear_budget(
        session, household=household, category_slug="makan", period=PERIOD
    )
    assert "Makan" in label
    assert await finance.list_budgets(session, household, PERIOD) == []

    with pytest.raises(finance.FinanceError, match="Belum ada anggaran"):
        await finance.clear_budget(
            session, household=household, category_slug="makan", period=PERIOD
        )


def test_render_budgets_shows_progress_and_overrun() -> None:
    from hb_db.repositories.views import BudgetStatus

    budgets = [
        BudgetStatus(
            category_id=__import__("uuid").UUID(int=1),
            slug="makan",
            name="Makan & Minum",
            icon="🍜",
            limit_minor=1_000_000,
            spent_minor=600_000,
        ),
        BudgetStatus(
            category_id=__import__("uuid").UUID(int=2),
            slug="transport",
            name="Transport",
            icon="🛵",
            limit_minor=200_000,
            spent_minor=250_000,
        ),
    ]
    text = finance.render_budgets(budgets, PERIOD, "IDR")

    assert "Anggaran Oktober 2026" in text
    assert "🟢" in text and "🔴" in text
    assert "60%" in text and "125%" in text
    assert "Rp 1.000.000" in text


def test_render_budgets_empty_explains_the_command() -> None:
    text = finance.render_budgets([], PERIOD, "IDR")
    assert "Belum ada anggaran" in text
    assert "/anggaran makan 1,5jt" in text


async def test_add_use_and_archive_accounts(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bca = await finance.add_account(session, household=household, name="  BCA  ", kind="bank")
    assert bca.name == "BCA"
    assert str(bca.kind) == "bank"

    used = await finance.use_account(session, user=owner, household=household, name="bca")
    assert used.id == bca.id
    assert owner.default_account_id == bca.id

    archived = await finance.archive_account(session, household=household, name="BCA")
    assert archived.is_archived
    remaining = await finance.list_accounts(session, household)
    assert [account.name for account in remaining] == ["Tunai"]


async def test_account_rules(session: AsyncSession, household: Household) -> None:
    with pytest.raises(finance.FinanceError, match="minimal 2"):
        await finance.add_account(session, household=household, name="B", kind="bank")
    with pytest.raises(finance.FinanceError, match="Jenis akun"):
        await finance.add_account(session, household=household, name="BCA", kind="crypto")
    with pytest.raises(finance.FinanceError, match="sudah ada"):
        await finance.add_account(session, household=household, name="Tunai", kind="cash")
    with pytest.raises(finance.FinanceError, match="satu-satunya akun"):
        await finance.archive_account(session, household=household, name="Tunai")


async def test_render_accounts_marks_the_default(
    session: AsyncSession, household: Household, owner: User
) -> None:
    rows = await finance.list_accounts(session, household)
    text = finance.render_accounts(rows, owner)

    assert "Tunai" in text
    assert "← dipakai" in text
    assert "/akun tambah BCA bank" in text


async def test_category_overview_includes_zeros(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await add(
        session,
        household,
        owner,
        account,
        amount=45_000,
        when=datetime(2026, 10, 2, 12, tzinfo=JAKARTA),
    )

    rows = await finance.category_overview(session, household, PERIOD)
    by_slug = {slug: (label, item) for slug, label, item in rows}

    assert "makan" in by_slug
    assert by_slug["makan"][1] is not None
    assert by_slug["makan"][1].total_minor == 45_000
    assert by_slug["hiburan"][1] is None

    text = finance.render_categories(rows, PERIOD, "IDR")
    assert "Makan & Minum · Rp 45.000 (100%)" in text
    assert "Hiburan · Rp 0" in text


async def test_stats_windows(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    # Today, earlier this week, and earlier this month.
    await add(
        session,
        household,
        owner,
        account,
        amount=10_000,
        when=datetime(2026, 10, 21, 9, tzinfo=JAKARTA),
    )
    await add(
        session,
        household,
        owner,
        account,
        amount=20_000,
        when=datetime(2026, 10, 19, 9, tzinfo=JAKARTA),
    )
    await add(
        session,
        household,
        owner,
        account,
        amount=70_000,
        when=datetime(2026, 10, 3, 9, tzinfo=JAKARTA),
    )
    await add(
        session,
        household,
        owner,
        account,
        amount=8_000_000,
        when=datetime(2026, 10, 21, 10, tzinfo=JAKARTA),
        category="gaji",
        merchant=None,
    )

    data = await finance.stats(session, household, now=NOW)

    assert data.today_minor == 10_000  # income is not spend
    assert data.week_minor == 30_000  # Monday the 19th onward
    assert data.month_minor == 100_000
    assert data.average_per_day == 100_000 // 21
    assert data.days_left == 10
    assert data.top_category is not None and data.top_category.slug == "makan"

    text = finance.render_stats(data, household, PERIOD)
    assert "Ringkasan Oktober 2026" in text
    assert "Rp 100.000" in text
    assert "sisa 10 hari" in text
