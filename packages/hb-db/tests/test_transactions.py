"""The ledger: writes, attribution, aggregations and the month boundary."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import CategoryKind, ExtractedItem, MonthPeriod, TransactionSource
from hb_db.models import Account, Household, Transaction, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import transactions as repo
from hb_db.repositories.categories import resolve
from hb_db.repositories.views import CSV_COLUMNS

JAKARTA = ZoneInfo("Asia/Jakarta")


def at(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=JAKARTA)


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
    source: TransactionSource = TransactionSource.TEXT,
    items: tuple[ExtractedItem, ...] = (),
) -> Transaction:
    category_row = await resolve(session, household.id, category)
    return await repo.create_transaction(
        session,
        household_id=household.id,
        created_by=user.id,
        account_id=account.id,
        category_id=category_row.id,
        amount_minor=amount,
        currency="IDR",
        occurred_at=when,
        merchant=merchant,
        source=source,
        items=items,
    )


async def test_create_and_view(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    tx = await add(
        session,
        household,
        owner,
        account,
        amount=45_000,
        when=at(2026, 10, 12),
        items=(ExtractedItem(name="Sate", total_amount=45_000, qty=Decimal(2)),),
    )
    view = await repo.to_view(session, tx)

    assert view.amount_minor == 45_000
    assert view.category_slug == "makan"
    assert view.member_name == "Ayu"
    assert view.items == [("Sate", 45_000)]
    assert "Rp 45.000" in repo.format_line(view)


async def test_household_scoping_hides_other_ledgers(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    tx = await add(session, household, owner, account, amount=10_000, when=at(2026, 10, 1))
    other, _ = await repo_household(session)
    assert await repo.get_transaction(session, tx.id, other.id) is None


async def repo_household(session: AsyncSession) -> tuple[Household, User]:
    from hb_db.repositories.households import bootstrap_household

    return await bootstrap_household(
        session, telegram_id=123_456, display_name="Lain", household_name="Rumah Lain"
    )


async def test_latest_for_member_ignores_other_members(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    from hb_db.repositories.households import create_member

    guest = await create_member(
        session, household_id=household.id, telegram_id=42, display_name="Budi"
    )
    await add(session, household, owner, account, amount=1_000, when=at(2026, 10, 2))
    mine = await add(session, household, owner, account, amount=2_000, when=at(2026, 10, 3))
    await add(session, household, guest, account, amount=3_000, when=at(2026, 10, 4))

    latest = await repo.latest_for_member(session, household.id, owner.id)
    assert latest is not None and latest.id == mine.id


async def test_editing_another_members_transaction_is_recorded(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    from hb_db.repositories.households import create_member

    editor = await create_member(
        session, household_id=household.id, telegram_id=42, display_name="Budi"
    )
    tx = await add(session, household, owner, account, amount=45_000, when=at(2026, 10, 12))

    edit = await repo.update_transaction(
        session,
        tx,
        editor=editor,
        amount_minor=54_000,
        reason="salah input",
    )
    assert edit is not None
    assert edit.edited_by == editor.id
    assert edit.original_author_id == owner.id
    assert edit.before["amount_minor"] == 45_000
    assert edit.after["amount_minor"] == 54_000
    assert tx.amount_minor == 54_000

    trail = await repo.history(session, edit.transaction_id)
    assert len(trail) == 1


async def test_no_op_edit_writes_no_audit_row(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    tx = await add(session, household, owner, account, amount=45_000, when=at(2026, 10, 12))
    edit = await repo.update_transaction(session, tx, editor=owner, amount_minor=45_000)
    assert edit is None


async def test_void_keeps_the_row_but_drops_it_from_reports(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    tx = await add(session, household, owner, account, amount=9_000, when=at(2026, 10, 5))
    await repo.void_transaction(session, tx, editor=owner)

    summary = await repo.summary(session, household.id, MonthPeriod(2026, 10))
    assert summary.expense_minor == 0
    assert (await repo.get_transaction(session, tx.id, household.id)) is not None


@pytest.mark.parametrize("hour", [0, 23])
async def test_month_boundary_is_jakarta_local(
    session: AsyncSession, household: Household, owner: User, account: Account, hour: int
) -> None:
    # 2026-11-01 00:30 Jakarta is still 31 October in UTC — it must count as November.
    await add(session, household, owner, account, amount=5_000, when=at(2026, 11, 1, 0, 30))
    october = await repo.summary(session, household.id, MonthPeriod(2026, 10))
    november = await repo.summary(session, household.id, MonthPeriod(2026, 11))
    assert october.expense_minor == 0
    assert november.expense_minor == 5_000


async def test_category_member_merchant_and_summary_aggregation(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    from hb_db.repositories.households import create_member

    guest = await create_member(
        session, household_id=household.id, telegram_id=42, display_name="Budi"
    )
    await add(
        session, household, owner, account, amount=45_000, when=at(2026, 10, 2), merchant="Sate"
    )
    await add(
        session, household, owner, account, amount=25_000, when=at(2026, 10, 3), merchant="Kopi"
    )
    await add(
        session,
        household,
        guest,
        account,
        amount=100_000,
        when=at(2026, 10, 4),
        category="transport",
        merchant="Shell",
    )
    await add(
        session,
        household,
        guest,
        account,
        amount=8_000_000,
        when=at(2026, 10, 5),
        category="gaji",
        merchant=None,
    )

    period = MonthPeriod(2026, 10)
    categories = await repo.category_totals(session, household.id, period)
    assert [(row.slug, row.total_minor) for row in categories] == [
        ("transport", 100_000),
        ("makan", 70_000),
    ]

    members = await repo.member_totals(session, household.id, period)
    assert members[0].name == "Budi" and members[0].total_minor == 100_000
    assert members[1].name == "Ayu" and members[1].total_minor == 70_000

    merchants = await repo.merchant_totals(session, household.id, period, limit=2)
    assert merchants[0].merchant == "Shell"
    assert len(merchants) == 2

    summary = await repo.summary(session, household.id, period)
    assert summary.expense_minor == 170_000
    assert summary.income_minor == 8_000_000
    assert summary.net_minor == 7_830_000
    assert summary.count == 4


async def test_export_rows_contract(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    tx = await add(session, household, owner, account, amount=45_000, when=at(2026, 10, 12, 19))
    await repo.attach_receipt(
        session,
        transaction_id=tx.id,
        telegram_file_id="file-abc",
        telegram_file_unique_id="uniq",
        sha256="a" * 64,
    )

    rows = await repo.export_rows(session, household.id, MonthPeriod(2026, 10))
    assert len(rows) == 1
    row = rows[0]
    assert (row.date, row.time) == ("2026-10-12", "19:00")
    assert (row.amount, row.currency, row.kind) == ("45000", "IDR", "pengeluaran")
    assert row.category == "Makan & Minum"
    assert row.member == "Ayu"
    assert row.receipt_file_id == "file-abc"
    assert row.transaction_id == str(tx.id)
    assert len(CSV_COLUMNS) == 13


async def test_duplicate_receipt_hash_is_detectable(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    first = await repo.attach_receipt(
        session,
        transaction_id=None,
        telegram_file_id="file-1",
        telegram_file_unique_id=None,
        sha256="b" * 64,
    )
    found = await repo.find_by_sha(session, "b" * 64)
    assert found is not None and found.id == first.id


async def test_budget_status_and_claim_idempotency(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    from hb_db.repositories import drafts as budgets_repo

    category = await resolve(session, household.id, "makan")
    await add(session, household, owner, account, amount=60_000, when=at(2026, 10, 9))
    await budgets_repo.upsert_budget(
        session,
        household_id=household.id,
        category_id=category.id,
        period=MonthPeriod(2026, 10),
        limit_minor=50_000,
    )

    statuses = await repo.budget_status(session, household.id, MonthPeriod(2026, 10))
    assert len(statuses) == 1
    status = statuses[0]
    assert status.spent_minor == 60_000
    assert status.over_budget
    assert status.remaining_minor == -10_000

    period = MonthPeriod(2026, 10)
    assert await drafts_repo.claim_delivery(session, household_id=household.id, period=period)
    assert not await drafts_repo.claim_delivery(session, household_id=household.id, period=period)

    await drafts_repo.release_delivery(session, household_id=household.id, period=period)
    assert await drafts_repo.claim_delivery(session, household_id=household.id, period=period)


async def test_budget_upsert_updates_instead_of_duplicating(
    session: AsyncSession, household: Household
) -> None:
    from hb_db.repositories import drafts as budgets_repo

    category = await resolve(session, household.id, "transport")
    period = MonthPeriod(2026, 10)
    await budgets_repo.upsert_budget(
        session, household_id=household.id, category_id=category.id, period=period, limit_minor=100
    )
    await budgets_repo.upsert_budget(
        session, household_id=household.id, category_id=category.id, period=period, limit_minor=200
    )
    statuses = await repo.budget_status(session, household.id, period)
    assert len(statuses) == 1 and statuses[0].limit_minor == 200

    assert await budgets_repo.delete_budget(
        session, household_id=household.id, category_id=category.id, period=period
    )


async def test_drafts_expire(session: AsyncSession, household: Household, owner: User) -> None:
    draft = await drafts_repo.create_draft(
        session,
        household_id=household.id,
        user_id=owner.id,
        chat_id=1,
        payload={"extracted": {"amount": 1000}},
        confidence=0.9,
        ttl=timedelta(seconds=-1),
    )
    assert await drafts_repo.expire_drafts(session) >= 1
    closed = await drafts_repo.get_draft(session, draft.id)
    assert closed is not None and closed.status == "discarded"


async def test_category_kind_filters_are_respected(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await add(
        session,
        household,
        owner,
        account,
        amount=500_000,
        when=at(2026, 10, 6),
        category="gaji",
    )
    expenses = await repo.category_totals(
        session, household.id, MonthPeriod(2026, 10), kind=CategoryKind.EXPENSE
    )
    income = await repo.category_totals(
        session, household.id, MonthPeriod(2026, 10), kind=CategoryKind.INCOME
    )
    assert expenses == []
    assert income[0].slug == "gaji"


# --------------------------------------------------------------------------- search and "today"


async def test_search_matches_text_amount_and_period(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await add(
        session,
        household,
        owner,
        account,
        amount=200_000,
        when=at(2026, 10, 2),
        merchant="Bensin mobil",
    )
    await add(
        session,
        household,
        owner,
        account,
        amount=45_000,
        when=at(2026, 10, 3),
        merchant="Sate taichan",
    )
    await add(
        session,
        household,
        owner,
        account,
        amount=600_000,
        when=at(2026, 11, 1),
        merchant="Bensin kapal",
    )
    phone = await add(
        session,
        household,
        owner,
        account,
        amount=80_000,
        when=at(2026, 10, 4),
        merchant=None,
        category="belanja",
    )
    phone.note = "beli 100% kopi"
    await session.flush()

    rows, total, count = await repo.search_transactions(session, household.id, text="bensin")
    assert {r.merchant for r in rows} == {"Bensin mobil", "Bensin kapal"}
    assert (total, count) == (800_000, 2)

    rows, total, count = await repo.search_transactions(
        session, household.id, text="bensin", min_amount=500_000
    )
    assert [r.merchant for r in rows] == ["Bensin kapal"] and (total, count) == (600_000, 1)

    rows, _, _ = await repo.search_transactions(session, household.id, max_amount=50_000)
    assert [r.merchant for r in rows] == ["Sate taichan"]

    # A literal % must not act as a wildcard: only the note containing "100%" matches.
    rows, _, _ = await repo.search_transactions(session, household.id, text="100%")
    assert [r.id for r in rows] == [phone.id]

    month = MonthPeriod(2026, 10)
    start, end = month.bounds_utc("Asia/Jakarta")
    rows, total, count = await repo.search_transactions(session, household.id, start=start, end=end)
    assert count == 3 and total == 200_000 + 45_000 + 80_000
    assert len(rows) == 3

    # Category names are searched too.
    rows, _, _ = await repo.search_transactions(session, household.id, text="makan")
    assert len(rows) == 3  # the three added with the default category "makan"


async def test_search_limit_keeps_the_total_of_every_match(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    for day in range(1, 6):
        await add(
            session,
            household,
            owner,
            account,
            amount=10_000 * day,
            when=at(2026, 10, day),
            merchant="Kopi",
        )

    rows, total, count = await repo.search_transactions(session, household.id, text="kopi", limit=2)
    assert len(rows) == 2 and count == 5 and total == 150_000
    assert rows[0].occurred_at > rows[1].occurred_at  # newest first


async def test_count_recorded_between_uses_created_at(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    from datetime import timedelta

    from hb_core import utcnow

    start = utcnow() - timedelta(hours=1)
    end = utcnow() + timedelta(hours=1)
    assert await repo.count_recorded_between(session, household.id, start=start, end=end) == 0

    await add(session, household, owner, account, amount=25_000, when=at(2026, 12, 1))
    assert await repo.count_recorded_between(session, household.id, start=start, end=end) == 1


# --------------------------------------------------------------------------- per-category queries


async def test_category_stats_merge_stores_and_pick_the_biggest(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    makan = await resolve(session, household.id, "makan")
    await add(
        session,
        household,
        owner,
        account,
        amount=60_000,
        when=at(2026, 10, 2),
        merchant="Starbucks",
    )
    await add(
        session,
        household,
        owner,
        account,
        amount=40_000,
        when=at(2026, 10, 9),
        merchant="starbucks ",
    )
    await add(
        session, household, owner, account, amount=30_000, when=at(2026, 10, 5), merchant="Bubur"
    )
    await add(
        session, household, owner, account, amount=10_000, when=at(2026, 10, 6), merchant=None
    )
    await add(
        session,
        household,
        owner,
        account,
        amount=500_000,
        when=at(2026, 10, 7),
        category="transport",
        merchant="Bensin",
    )
    await add(
        session,
        household,
        owner,
        account,
        amount=70_000,
        when=at(2026, 11, 1),
        merchant="Bulan lain",
    )
    month = MonthPeriod(2026, 10)

    assert await repo.category_stats(session, household.id, month, makan.id) == (140_000, 4)
    assert await repo.category_stats(session, household.id, month.next(), makan.id) == (70_000, 1)

    stores = await repo.category_merchant_totals(session, household.id, month, makan.id)
    assert stores[0].merchant == "Starbucks"  # spelled as it was typed most often, tie → first
    assert [(s.merchant.strip().lower(), s.total_minor, s.count) for s in stores] == [
        ("starbucks", 100_000, 2),  # two spellings merged
        ("bubur", 30_000, 1),
        ("tanpa nama", 10_000, 1),  # entries with no merchant
    ]

    biggest = await repo.largest_in_category(session, household.id, month, makan.id, limit=2)
    assert [t.amount_minor for t in biggest] == [60_000, 40_000]
    assert all(t.category_id == makan.id for t in biggest)  # never the 500.000 Transport entry


async def test_category_stats_ignore_void_transactions(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    makan = await resolve(session, household.id, "makan")
    tx = await add(session, household, owner, account, amount=25_000, when=at(2026, 10, 3))
    await repo.void_transaction(session, tx, editor=owner, reason="test")

    assert await repo.category_stats(session, household.id, MonthPeriod(2026, 10), makan.id) == (
        0,
        0,
    )
    assert (
        await repo.category_merchant_totals(session, household.id, MonthPeriod(2026, 10), makan.id)
        == []
    )


async def test_category_merchant_totals_use_the_note_when_there_is_no_store(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    makan = await resolve(session, household.id, "makan")
    first = await add(
        session, household, owner, account, amount=135_000, when=at(2026, 10, 2), merchant=None
    )
    first.note = "cuci mobil"
    second = await add(
        session, household, owner, account, amount=20_000, when=at(2026, 10, 3), merchant="  "
    )
    second.note = "Cuci Mobil "
    third = await add(
        session, household, owner, account, amount=5_000, when=at(2026, 10, 4), merchant=None
    )
    third.note = None
    await session.flush()

    stores = await repo.category_merchant_totals(
        session, household.id, MonthPeriod(2026, 10), makan.id
    )

    assert [(s.merchant.lower(), s.total_minor, s.count) for s in stores] == [
        ("cuci mobil", 155_000, 2),  # note used, spellings merged
        ("tanpa nama", 5_000, 1),
    ]
