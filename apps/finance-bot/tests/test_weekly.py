"""Weekly summary: numbers, the unusual-spending note, and the text."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.services import weekly
from finance_bot.services.weekly import CategoryTotal, find_spikes
from hb_core import MonthPeriod, WeekPeriod, format_amount
from hb_db.models import Account, Household, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import transactions as tx_repo
from hb_db.repositories.categories import resolve

JAKARTA = ZoneInfo("Asia/Jakarta")
WEEK = WeekPeriod(2026, 52)  # Mon 21 – Sun 27 Dec 2026


def _cat(slug: str, total: int, name: str | None = None) -> CategoryTotal:
    return CategoryTotal(
        category_id=uuid4(),
        slug=slug,
        name=name or slug.title(),
        icon="🍜",
        total_minor=total,
        count=1,
    )


def _same_id(slug: str, total: int, known: dict[str, CategoryTotal]) -> CategoryTotal:
    base = known[slug]
    return CategoryTotal(
        category_id=base.category_id,
        slug=base.slug,
        name=base.name,
        icon=base.icon,
        total_minor=total,
        count=1,
    )


def test_a_category_at_twice_its_average_and_100k_more_is_flagged() -> None:
    current = [_cat("makan", 1_200_000)]
    history = [[_same_id("makan", 300_000, {"makan": current[0]})] for _ in range(4)]
    spikes = find_spikes(current, history)

    assert len(spikes) == 1
    spike = spikes[0]
    assert spike.slug == "makan" and spike.total_minor == 1_200_000
    assert spike.average_minor == 300_000 and spike.ratio == 4.0


def test_both_thresholds_are_needed() -> None:
    # 2.6× the average, but only Rp 80.000 more: below the Rp 100.000 floor.
    small_gap = _cat("makan", 130_000)
    history = [[_same_id("makan", 50_000, {"makan": small_gap})] for _ in range(4)]
    assert find_spikes([small_gap], history) == []

    # Big gap, but under 2× the average.
    below_ratio = _cat("makan", 290_000)
    history = [[_same_id("makan", 150_000, {"makan": below_ratio})] for _ in range(4)]
    assert find_spikes([below_ratio], history) == []

    # Exactly at both: 300k vs 150k average.
    edge = _cat("makan", 300_000)
    history = [[_same_id("makan", 150_000, {"makan": edge})] for _ in range(4)]
    spikes = find_spikes([edge], history)
    assert len(spikes) == 1 and spikes[0].ratio == 2.0


def test_a_category_with_no_history_needs_a_real_amount_to_be_flagged() -> None:
    big = _cat("kesehatan", 150_000)
    no_history: list[list[CategoryTotal]] = [[], [], [], []]
    spikes = find_spikes([big], no_history)
    assert len(spikes) == 1 and spikes[0].ratio is None  # shown as "baru minggu ini"

    small = _cat("kesehatan", 90_000)
    assert find_spikes([small], no_history) == []


def test_at_most_three_spikes_biggest_overspend_first() -> None:
    current = [_cat("a", 1_000_000), _cat("b", 300_000), _cat("c", 400_000), _cat("d", 900_000)]
    by_slug = {c.slug: c for c in current}
    history = []
    for _ in range(4):
        history.append(
            [
                _same_id("a", 10_000, by_slug),
                _same_id("b", 10_000, by_slug),
                _same_id("c", 10_000, by_slug),
                _same_id("d", 10_000, by_slug),
            ]
        )
    spikes = find_spikes(current, history)
    assert [s.slug for s in spikes] == ["a", "d", "c"]


# --------------------------------------------------------------------------- with a database


def _at(year: int, month: int, day: int, hour: int = 12) -> datetime:
    return datetime(year, month, day, hour, tzinfo=JAKARTA)


async def _add(
    session: AsyncSession,
    household: Household,
    user: User,
    account: Account,
    *,
    amount: int,
    when: datetime,
    category: str = "makan",
    merchant: str = "Warung",
) -> None:
    row = await resolve(session, household.id, category)
    await tx_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=user.id,
        account_id=account.id,
        category_id=row.id,
        amount_minor=amount,
        currency="IDR",
        occurred_at=when,
        merchant=merchant,
    )


async def test_build_weekly_reads_last_week_and_the_week_before(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await _add(session, household, owner, account, amount=200_000, when=_at(2026, 12, 22))
    await _add(session, household, owner, account, amount=100_000, when=_at(2026, 12, 26))
    await _add(
        session, household, owner, account, amount=150_000, when=_at(2026, 12, 15)
    )  # week 51

    data = await weekly.build_weekly(session, household, WEEK, month=MonthPeriod(2026, 12))

    assert data.summary.expense_minor == 300_000 and data.summary.count == 2
    assert data.previous.expense_minor == 150_000
    assert [c.total_minor for c in data.categories] == [300_000]
    assert data.members and data.members[0].total_minor == 300_000
    # 300k this week against 150k in the week before over a four-week window is a spike.
    assert [s.slug for s in data.spikes] == ["makan"]


async def test_a_big_week_compared_with_the_four_before_it_is_flagged_in_the_text(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    # Four quiet weeks (weeks 48–51) then a 250k week 52 in Makan.
    for day in (26, 30):  # late November (week 48/49) and early December
        await _add(session, household, owner, account, amount=10_000, when=_at(2026, 11, day))
    for day in (8, 15):  # weeks 50 and 51: 10k each
        await _add(session, household, owner, account, amount=1_000, when=_at(2026, 12, day))
    await _add(session, household, owner, account, amount=250_000, when=_at(2026, 12, 23))

    data = await weekly.build_weekly(session, household, WEEK, month=MonthPeriod(2026, 12))
    assert data.spikes and data.spikes[0].slug == "makan"
    text = weekly.render_weekly(data)

    assert "Ringkasan minggu lalu" in text
    assert "Minggu 52, 2026" in text and "21–27 Des 2026" in text
    assert "250.000" in text
    assert "Kategori teratas" in text and "Per anggota" in text
    assert "Lonjakan" in text and "rata-rata 4 minggu terakhir" in text


async def test_the_text_shows_rising_or_falling_vs_last_week_and_budgets_over_80_percent(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await _add(session, household, owner, account, amount=200_000, when=_at(2026, 12, 22))
    await _add(session, household, owner, account, amount=100_000, when=_at(2026, 12, 15))
    category = await resolve(session, household.id, "makan")
    await drafts_repo.upsert_budget(
        session,
        household_id=household.id,
        category_id=category.id,
        period=MonthPeriod(2026, 12),
        limit_minor=150_000,
        currency="IDR",
    )

    data = await weekly.build_weekly(session, household, WEEK, month=MonthPeriod(2026, 12))
    text = weekly.render_weekly(data)

    assert "▲ 100% lebih besar dari minggu sebelumnya" in text
    # The whole month counts (the previous week is still December): 300k of a 150k limit.
    assert "Anggaran bulan ini" in text and "200%" in text and "🔴" in text


async def test_a_quiet_week_says_nothing_to_compare_with(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await _add(session, household, owner, account, amount=50_000, when=_at(2026, 12, 22))
    data = await weekly.build_weekly(session, household, WEEK, month=MonthPeriod(2026, 12))
    text = weekly.render_weekly(data)
    assert "belum ada pembanding" in text
    assert "Lonjakan" not in text and "Anggaran bulan ini" not in text
    assert format_amount(50_000) in text
