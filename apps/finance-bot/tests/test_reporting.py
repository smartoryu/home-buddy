"""Report rendering, the chart URL, the CSV contract and graceful chart failures."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.services import reporting
from hb_core import MonthPeriod, TransactionSource
from hb_db.models import Account, Household, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.categories import resolve
from hb_db.repositories.households import create_member

JAKARTA = ZoneInfo("Asia/Jakarta")
PERIOD = MonthPeriod(2026, 10)


def at(day: int, hour: int = 12) -> datetime:
    return datetime(2026, 10, day, hour, tzinfo=JAKARTA)


async def add(
    session: AsyncSession,
    household: Household,
    user: User,
    account: Account,
    *,
    amount: int,
    day: int,
    category: str = "makan",
    merchant: str | None = "Warung",
) -> None:
    category_row = await resolve(session, household.id, category)
    await transactions_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=user.id,
        account_id=account.id,
        category_id=category_row.id,
        amount_minor=amount,
        currency="IDR",
        occurred_at=at(day),
        merchant=merchant,
        source=TransactionSource.TEXT,
    )


async def seed_month(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await add(session, household, owner, account, amount=45_000, day=2, merchant="Sate")
    await add(session, household, owner, account, amount=25_000, day=3, merchant="Kopi")
    await add(
        session,
        household,
        owner,
        account,
        amount=100_000,
        day=4,
        category="transport",
        merchant="Shell",
    )
    await add(
        session, household, owner, account, amount=8_000_000, day=5, category="gaji", merchant=None
    )


async def test_report_aggregates(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await seed_month(session, household, owner, account)
    report = await reporting.build_report(session, household, PERIOD)

    assert report.summary.expense_minor == 170_000
    assert report.summary.income_minor == 8_000_000
    assert report.summary.count == 4
    assert [category.slug for category in report.categories] == ["transport", "makan"]
    assert report.members[0].name == "Ayu"
    assert report.merchants[0].merchant == "Shell"
    assert not report.empty


async def test_render_includes_everything_that_matters(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await seed_month(session, household, owner, account)
    text = reporting.render(await reporting.build_report(session, household, PERIOD), household)

    assert "Laporan Oktober 2026" in text
    assert "Rp 170.000" in text
    assert "Rp 8.000.000" in text
    assert "Per kategori" in text
    assert "Makan & Minum" in text
    assert "Shell" in text
    assert "belum ada pembanding bulan lalu" in text
    assert "4 transaksi" in text


async def test_render_compares_with_the_previous_month(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await add(session, household, owner, account, amount=100_000, day=2)  # October
    category = await resolve(session, household.id, "makan")
    account_row = await session.get(Account, account.id)
    await transactions_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=owner.id,
        account_id=account_row.id,  # type: ignore[union-attr]
        category_id=category.id,
        amount_minor=80_000,
        currency="IDR",
        occurred_at=datetime(2026, 9, 15, 12, tzinfo=JAKARTA),
        merchant="Sate",
        source=TransactionSource.TEXT,
    )

    report = await reporting.build_report(session, household, PERIOD)
    assert report.delta_minor == 20_000
    assert report.delta_share == pytest.approx(0.25)
    assert "▲" in reporting.render(report, household)


async def test_render_empty_month_explains_what_to_do(household: Household) -> None:
    from hb_db.repositories.views import MonthSummary

    report = reporting.Report(
        period=PERIOD,
        summary=MonthSummary(period=PERIOD.key),
        previous=MonthSummary(period="2026-09"),
        categories=[],
        members=[],
        merchants=[],
    )
    text = reporting.render(report, household)

    assert report.empty
    assert "Belum ada transaksi" in text
    assert "makan siang 45rb" in text


async def test_budgets_are_shown_with_overruns(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    category = await resolve(session, household.id, "makan")
    await add(session, household, owner, account, amount=60_000, day=9)
    await drafts_repo.upsert_budget(
        session,
        household_id=household.id,
        category_id=category.id,
        period=PERIOD,
        limit_minor=50_000,
    )

    report = await reporting.build_report(session, household, PERIOD)
    text = reporting.render(report, household)

    assert "Anggaran" in text
    assert "🔴" in text
    assert "lebih Rp 10.000" in text


async def test_chart_url_is_a_quickchart_doughnut(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await seed_month(session, household, owner, account)
    report = await reporting.build_report(session, household, PERIOD)
    url = reporting.chart_url(report, household, "https://quickchart.io/chart")

    assert url is not None
    assert url.startswith("https://quickchart.io/chart?c=")
    assert "doughnut" in url or "%22doughnut%22" in url
    assert "620" in url


def test_chart_url_is_none_without_data(household: Household) -> None:
    from hb_db.repositories.views import MonthSummary

    report = reporting.Report(
        period=PERIOD,
        summary=MonthSummary(period=PERIOD.key),
        previous=MonthSummary(period="2026-09"),
        categories=[],
        members=[],
        merchants=[],
    )
    assert reporting.chart_url(report, household, "https://quickchart.io/chart") is None


class FakeResponse:
    def __init__(self, status: int, content: bytes) -> None:
        self.status_code = status
        self.content = content

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "boom",
                request=httpx.Request("GET", "https://quickchart.io"),
                response=httpx.Response(self.status_code),  # type: ignore[arg-type]
            )


class FakeClient:
    def __init__(self, response: FakeResponse | Exception) -> None:
        self.response = response

    async def get(self, url: str) -> FakeResponse:
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


PNG = b"\x89PNG\r\n\x1a\n" + b"fake"


async def test_fetch_chart_returns_bytes() -> None:
    client = FakeClient(FakeResponse(200, PNG))
    assert await reporting.fetch_chart("https://x", client=client) == PNG  # type: ignore[arg-type]


async def test_fetch_chart_survives_http_errors() -> None:
    client = FakeClient(httpx.ConnectError("no route"))
    assert await reporting.fetch_chart("https://x", client=client) is None  # type: ignore[arg-type]


async def test_fetch_chart_rejects_a_non_png_body() -> None:
    client = FakeClient(FakeResponse(200, b"<html>nope</html>"))
    assert await reporting.fetch_chart("https://x", client=client) is None  # type: ignore[arg-type]


async def test_fetch_chart_without_url_does_nothing() -> None:
    assert await reporting.fetch_chart(None) is None


async def test_csv_has_the_documented_columns_and_a_bom(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    from hb_db.repositories.views import CSV_COLUMNS

    await add(session, household, owner, account, amount=45_000, day=12, merchant="Sate")
    payload, filename, count = await reporting.export_bytes(session, household, PERIOD)

    assert count == 1
    assert filename == "home-buddy-rumah-ayu-2026-10.csv"
    assert payload.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel

    decoded = payload.decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(decoded)))
    assert list(rows[0].keys()) == list(CSV_COLUMNS)
    assert rows[0]["amount"] == "45000"
    assert rows[0]["category"] == "Makan & Minum"
    assert rows[0]["member"] == "Ayu"
    assert rows[0]["date"] == "2026-10-12"


async def test_export_of_a_month_with_two_members(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    guest = await create_member(
        session, household_id=household.id, telegram_id=900, display_name="Budi"
    )
    await add(session, household, owner, account, amount=10_000, day=2)
    await add(session, household, guest, account, amount=20_000, day=3, category="transport")

    payload, _filename, count = await reporting.export_bytes(session, household, PERIOD)
    rows = list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))))

    assert count == 2
    assert {row["member"] for row in rows} == {"Ayu", "Budi"}
