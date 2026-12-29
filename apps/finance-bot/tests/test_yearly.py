"""Year in review: the data, the text, the chart URL, the job and /tahunan."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.handlers import yearly as handler
from finance_bot.services import yearly as service
from hb_core import YearPeriod, format_amount
from hb_db.models import Account, Household, User
from hb_db.repositories import transactions as tx_repo
from hb_db.repositories.categories import resolve

JAKARTA = ZoneInfo("Asia/Jakarta")


async def _add(
    session: AsyncSession,
    household: Household,
    owner: User,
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
        created_by=owner.id,
        account_id=account.id,
        category_id=row.id,
        amount_minor=amount,
        currency="IDR",
        occurred_at=when,
        merchant=merchant,
    )


async def _seed(session: AsyncSession, household: Household, owner: User, account: Account) -> None:
    await _add(
        session,
        household,
        owner,
        account,
        amount=100_000,
        when=datetime(2026, 1, 15, 12, tzinfo=JAKARTA),
        merchant="Warung",
    )
    await _add(
        session,
        household,
        owner,
        account,
        amount=400_000,
        when=datetime(2026, 6, 10, 12, tzinfo=JAKARTA),
        category="transport",
        merchant="Bensin",
    )
    await _add(
        session,
        household,
        owner,
        account,
        amount=250_000,
        when=datetime(2026, 12, 5, 12, tzinfo=JAKARTA),
        category="belanja",
        merchant="Indomaret",
    )
    await _add(
        session,
        household,
        owner,
        account,
        amount=200_000,
        when=datetime(2025, 3, 1, 12, tzinfo=JAKARTA),
        merchant="Toko Lama",
    )


async def test_build_yearly_collects_the_whole_year(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await _seed(session, household, owner, account)

    data = await service.build_yearly(session, household, YearPeriod(2026))

    assert data.summary.expense_minor == 750_000 and data.summary.count == 3
    assert data.previous.expense_minor == 200_000
    assert len(data.monthly) == 12 and data.monthly[5].expense_minor == 400_000
    assert next(c.slug for c in data.categories) in {"makan", "transport", "belanja"}
    assert data.merchants and data.merchants[0].merchant == "Bensin"
    assert data.members and data.members[0].total_minor == 750_000
    assert data.biggest_month is not None and data.biggest_month.period == "2026-06"
    assert data.quietest_month is not None and data.quietest_month.period == "2026-01"
    assert data.largest is not None and data.largest.amount_minor == 400_000
    assert data.largest.merchant == "Bensin"


async def test_render_yearly_has_the_numbers_and_the_story(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await _seed(session, household, owner, account)
    data = await service.build_yearly(session, household, YearPeriod(2026))
    text = service.render_yearly(data)

    assert "Rekap tahunan 2026" in text and "Rumah Ayu" in text
    assert format_amount(750_000) in text and "3 transaksi" in text
    assert "lebih besar dari Tahun 2025" in text and format_amount(200_000) in text
    assert "Kategori teratas" in text and "Toko teratas" in text and "Bensin" in text
    assert "Per anggota" in text and "Ayu" in text
    assert "Terbesar: Juni 2026" in text and "Paling tenang: Januari 2026" in text
    assert "Pengeluaran terbesar" in text and "400.000" in text


async def test_an_empty_year_says_so_and_has_no_chart(
    session: AsyncSession, household: Household
) -> None:
    data = await service.build_yearly(session, household, YearPeriod(2026))
    text = service.render_yearly(data)
    assert "Belum ada catatan" in text
    assert service.chart_url(data, "https://quickchart.io/chart") is None


async def test_chart_url_is_a_quickchart_bar_chart_of_twelve_months(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await _seed(session, household, owner, account)
    data = await service.build_yearly(session, household, YearPeriod(2026))

    url = service.chart_url(data, "https://quickchart.io/chart")
    assert url is not None and url.startswith("https://quickchart.io/chart?c=")
    assert "w=620" in url
    config = service.chart_config(data)
    assert config["type"] == "bar"
    assert config["data"]["labels"][5] == "Jun"
    assert config["data"]["datasets"][0]["data"][5] == 400_000
    assert config["data"]["datasets"][0]["data"][0] == 100_000


# --------------------------------------------------------------------------- /tahunan


class FakeBot:
    def __init__(self) -> None:
        self.photos: list[dict[str, Any]] = []

    async def send_photo(self, **kwargs: Any) -> None:
        self.photos.append(kwargs)


class FakeMessage:
    def __init__(self, text: str, *, chat_type: str = "group") -> None:
        self.text = text
        self.chat = SimpleNamespace(id=-100777, type=chat_type)
        self.message_id = 860
        self.answers: list[dict[str, Any]] = []

    async def answer(self, text: str, **kwargs: Any) -> None:
        self.answers.append({"text": text, **kwargs})


async def _tahunan(
    session: AsyncSession, household: Household, args: str | None, bot: FakeBot | None = None
) -> FakeMessage:
    message = FakeMessage(f"/tahunan {args or ''}")
    await handler.yearly_command(
        message,  # type: ignore[arg-type]
        SimpleNamespace(args=args),  # type: ignore[arg-type]
        session,
        household,
        SimpleNamespace(quickchart_url="https://quickchart.io/chart"),  # type: ignore[arg-type]
        bot or FakeBot(),
    )
    return message


async def test_tahunan_shows_a_past_year(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await _seed(session, household, owner, account)
    message = await _tahunan(session, household, "2026")
    assert "Rekap tahunan 2026" in message.answers[0]["text"]
    assert "750.000" in message.answers[0]["text"]
    assert message.answers[0]["reply_to_message_id"] == 860


async def test_tahunan_defaults_to_last_year_and_reports_bad_input(
    session: AsyncSession, household: Household
) -> None:
    from hb_core import to_local, utcnow

    last_year = to_local(utcnow(), household.timezone).year - 1
    default = await _tahunan(session, household, None)
    assert f"Rekap tahunan {last_year}" in default.answers[0]["text"]

    bad = await _tahunan(session, household, "dua ribu")
    assert "/tahunan 2025" in bad.answers[0]["text"]

    future = await _tahunan(session, household, "3000")
    assert "belum lewat" in future.answers[0]["text"]


async def test_tahunan_sends_the_chart_when_one_can_be_fetched(
    session: AsyncSession,
    household: Household,
    owner: User,
    account: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from finance_bot.services import reporting

    await _seed(session, household, owner, account)

    async def fake_chart(url: str | None, **_: Any) -> bytes:
        assert url is not None
        return b"\x89PNG\r\n\x1a\nfake"

    monkeypatch.setattr(reporting, "fetch_chart", fake_chart)
    bot = FakeBot()
    await _tahunan(session, household, "2026", bot)

    assert len(bot.photos) == 1
    photo = bot.photos[0]
    assert photo["chat_id"] == -100777
    assert "2026" in photo["caption"]
    assert photo["reply_to_message_id"] == 860
