"""/laporan <kategori>: argument parsing, the per-category report, its chart and the buttons."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.handlers import reports as handler
from finance_bot.keyboards.reports import (
    back_keyboard,
    category_keyboard,
    parse_callback,
)
from finance_bot.services import category_report as service
from finance_bot.services import reporting
from hb_core import MonthPeriod, format_amount
from hb_db.models import Account, Household, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import transactions as tx_repo
from hb_db.repositories.categories import resolve
from hb_db.repositories.views import CategoryTotal, MerchantTotal

JAKARTA = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 30, 10, 0, tzinfo=JAKARTA)
DEC = MonthPeriod(2026, 12)


# --------------------------------------------------------------------------- arguments


def test_parse_report_args_months_and_categories() -> None:
    parse = lambda raw: service.parse_report_args(raw, now=NOW)  # noqa: E731
    assert parse("") == (DEC, None)
    assert parse("2026-09") == (MonthPeriod(2026, 9), None)
    assert parse("september") == (MonthPeriod(2026, 9), None)
    assert parse("makan") == (DEC, "makan")
    assert parse("2026-09 makan") == (MonthPeriod(2026, 9), "makan")
    assert parse("oktober transport") == (MonthPeriod(2026, 10), "transport")
    assert parse("transport oktober") == (MonthPeriod(2026, 10), "transport")
    assert parse("okt 2025 makan") == (MonthPeriod(2025, 10), "makan")
    assert parse("Makan & Minum") == (DEC, "makan")
    assert parse("lain-lain") == (DEC, "lain-lain")


def test_unknown_words_and_bad_months_are_refused() -> None:
    with pytest.raises(service.ReportArgError, match="ngawur"):
        service.parse_report_args("ngawur", now=NOW)
    with pytest.raises(service.ReportArgError):
        service.parse_report_args("2026-13", now=NOW)
    with pytest.raises(service.ReportArgError):
        service.parse_report_args("2026-09 makan ngawur", now=NOW)


def test_category_slug_accepts_slug_name_and_first_word() -> None:
    assert service.category_slug("makan") == "makan"
    assert service.category_slug("MAKAN & MINUM") == "makan"
    assert service.category_slug("kesehatan") == "kesehatan"
    assert service.category_slug("") is None
    assert service.category_slug("bukan kategori") is None


# --------------------------------------------------------------------------- buttons


def _cat(slug: str, name: str, total: int = 1) -> CategoryTotal:
    from uuid import uuid4

    return CategoryTotal(
        category_id=uuid4(), slug=slug, name=name, icon="🍜", total_minor=total, count=1
    )


def test_category_buttons_are_two_per_row_in_report_order() -> None:
    markup = category_keyboard(
        [
            _cat("makan", "Makan & Minum"),
            _cat("transport", "Transport"),
            _cat("belanja", "Belanja"),
        ],
        DEC,
    )
    rows = markup.inline_keyboard
    assert [len(row) for row in rows] == [2, 1]
    assert rows[0][0].callback_data == "rep:c:makan:202612"
    assert rows[1][0].callback_data == "rep:c:belanja:202612"
    assert all(len(b.callback_data.encode()) <= 64 for row in rows for b in row)
    assert back_keyboard(DEC).inline_keyboard[0][0].callback_data == "rep:o:202612"


def test_callback_parsing() -> None:
    assert parse_callback("rep:c:lain-lain:202601") == ("c", "lain-lain", MonthPeriod(2026, 1))
    assert parse_callback("rep:o:202612") == ("o", None, DEC)
    for bad in (
        "rep:c:202612",
        "rep:x:makan:202612",
        "rep:c:makan:2026",
        "rep:c:makan:202613",
        "",
        None,
    ):
        assert parse_callback(bad) is None, bad


# --------------------------------------------------------------------------- the report


async def _add(
    session: AsyncSession,
    household: Household,
    owner: User,
    account: Account,
    *,
    amount: int,
    when: datetime,
    category: str = "makan",
    merchant: str | None = "Warung",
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
    d = lambda day: datetime(2026, 12, day, 12, tzinfo=JAKARTA)  # noqa: E731
    await _add(session, household, owner, account, amount=300_000, when=d(2), merchant="Starbucks")
    await _add(session, household, owner, account, amount=100_000, when=d(9), merchant="starbucks")
    await _add(
        session, household, owner, account, amount=80_000, when=d(5), merchant="Warteg Bu Sari"
    )
    await _add(session, household, owner, account, amount=20_000, when=d(6), merchant=None)
    await _add(
        session,
        household,
        owner,
        account,
        amount=500_000,
        when=d(7),
        category="transport",
        merchant="Bensin",
    )
    await _add(  # last month, for the comparison
        session,
        household,
        owner,
        account,
        amount=250_000,
        when=datetime(2026, 11, 10, 12, tzinfo=JAKARTA),
        merchant="Lama",
    )


async def test_the_report_totals_share_average_and_change(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await _seed(session, household, owner, account)
    report = await service.build_category_report(session, household, DEC, "makan")
    text = service.render_category_report(report)

    assert report.total_minor == 500_000 and report.count == 4 and report.average_minor == 125_000
    assert "Makan &amp; Minum" in text or "Makan & Minum" in text
    assert "Desember 2026" in text
    assert format_amount(500_000) in text and "50%" in text  # of 1.000.000 spend this month
    assert "4 transaksi" in text and format_amount(125_000) in text
    assert "▲ 100%" in text  # 500k vs 250k in November
    assert "Toko / barang teratas" in text
    assert text.index("Starbucks") < text.index("Warteg")  # merged and biggest first
    assert format_amount(400_000) in text and "(2×)" in text
    assert "Tanpa nama" in text
    assert "Terbesar" in text and format_amount(300_000) in text


async def test_a_budget_for_the_category_is_shown(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await _seed(session, household, owner, account)
    makan = await resolve(session, household.id, "makan")
    await drafts_repo.upsert_budget(
        session,
        household_id=household.id,
        category_id=makan.id,
        period=DEC,
        limit_minor=400_000,
        currency="IDR",
    )
    text = service.render_category_report(
        await service.build_category_report(session, household, DEC, "makan")
    )
    assert "🔴 Anggaran" in text and format_amount(100_000) in text  # over by 100k


async def test_an_empty_category_says_so(session: AsyncSession, household: Household) -> None:
    report = await service.build_category_report(session, household, DEC, "hiburan")
    assert report.empty
    assert "Belum ada transaksi" in service.render_category_report(report)
    assert service.chart_url(report, "https://quickchart.io/chart") is None


async def test_the_list_is_capped_and_the_rest_is_counted(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    for index in range(9):
        await _add(
            session,
            household,
            owner,
            account,
            amount=10_000 * (index + 1),
            when=datetime(2026, 12, 3, 12, tzinfo=JAKARTA),
            merchant=f"Toko {index}",
        )
    report = await service.build_category_report(session, household, DEC, "makan")
    text = service.render_category_report(report)

    assert len(report.merchants) == 9
    assert text.count("🏪") == service.TOP_ITEMS
    assert "… 4 lainnya" in text and format_amount(10_000 + 20_000 + 30_000 + 40_000) in text


# --------------------------------------------------------------------------- the chart


def _merchants(*pairs: tuple[str, int]) -> list[MerchantTotal]:
    return [MerchantTotal(merchant=name, total_minor=amount, count=1) for name, amount in pairs]


def test_chart_bars_fold_the_tail_into_lainnya_and_shorten_long_names() -> None:
    merchants = _merchants(*[(f"Toko {i}", 100 - i) for i in range(9)])
    bars = service.chart_bars(merchants)
    assert len(bars) == service.CHART_BARS + 1
    assert bars[-1][0] == "Lainnya (3)"
    assert bars[-1][1] == sum(m.total_minor for m in merchants[service.CHART_BARS :])

    long = service.chart_bars(_merchants(("x" * 60, 5)))
    assert long[0][0].endswith("…") and len(long[0][0]) == service.LABEL_MAX


async def test_the_chart_is_a_horizontal_bar_of_stores_and_needs_two_of_them(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await _seed(session, household, owner, account)
    report = await service.build_category_report(session, household, DEC, "makan")
    url = service.chart_url(report, "https://quickchart.io/chart")

    assert url is not None and url.startswith("https://quickchart.io/chart?c=")
    config = service.chart_config(report)
    assert config["type"] == "horizontalBar"
    assert config["data"]["labels"][0].lower() == "starbucks"
    assert config["data"]["datasets"][0]["data"][0] == 400_000

    # one single store: nothing to compare, so no chart
    only = await service.build_category_report(session, household, DEC, "transport")
    assert len(only.merchants) == 1 and service.chart_url(only, "https://x/chart") is None


# --------------------------------------------------------------------------- the handler


class FakeBot:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.photos: list[dict[str, Any]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> None:
        self.messages.append({"chat_id": chat_id, "text": text, **kwargs})

    async def send_photo(self, chat_id: int, photo: Any, **kwargs: Any) -> None:
        self.photos.append({"chat_id": chat_id, **kwargs})

    async def send_document(self, chat_id: int, document: Any, **kwargs: Any) -> None:
        return None


class FakeMessage:
    def __init__(self) -> None:
        self.chat = SimpleNamespace(id=-100777, type="group")
        self.answers: list[str] = []

    async def answer(self, text: str, **_: Any) -> None:
        self.answers.append(text)


@pytest.fixture
def fake_chart(monkeypatch: pytest.MonkeyPatch) -> None:
    async def chart(url: str | None, **_: Any) -> bytes | None:
        return b"\x89PNG\r\n\x1a\nfake" if url else None

    monkeypatch.setattr(reporting, "fetch_chart", chart)


def _settings() -> Any:
    return SimpleNamespace(quickchart_url="https://quickchart.io/chart")


async def _laporan(
    session: AsyncSession, household: Household, args: str | None, bot: FakeBot
) -> FakeMessage:
    message = FakeMessage()
    await handler.report(
        message,  # type: ignore[arg-type]
        SimpleNamespace(args=args),  # type: ignore[arg-type]
        session,
        household,
        _settings(),
        bot,  # type: ignore[arg-type]
    )
    return message


async def test_laporan_with_a_category_sends_that_categorys_report_and_chart(
    session: AsyncSession, household: Household, owner: User, account: Account, fake_chart: None
) -> None:
    await _seed(session, household, owner, account)
    bot = FakeBot()
    await _laporan(session, household, "2026-12 makan", bot)

    assert len(bot.messages) == 1 and len(bot.photos) == 1
    sent = bot.messages[0]
    assert sent["chat_id"] == -100777 and "Toko / barang teratas" in sent["text"]
    assert sent["reply_markup"].inline_keyboard[0][0].callback_data == "rep:o:202612"
    assert "makan" in bot.photos[0]["caption"].lower() or "Makan" in bot.photos[0]["caption"]


async def test_plain_laporan_gets_a_button_per_category(
    session: AsyncSession, household: Household, owner: User, account: Account, fake_chart: None
) -> None:
    await _seed(session, household, owner, account)
    bot = FakeBot()
    await _laporan(session, household, "2026-12", bot)

    overview = bot.messages[0]
    assert "Per kategori" in overview["text"]
    callbacks = [b.callback_data for row in overview["reply_markup"].inline_keyboard for b in row]
    assert callbacks == ["rep:c:makan:202612", "rep:c:transport:202612"]  # biggest first
    assert len(bot.photos) == 1  # the donut, as before


async def test_an_unknown_category_explains_and_shows_the_help(
    session: AsyncSession, household: Household
) -> None:
    bot = FakeBot()
    message = await _laporan(session, household, "ngawur", bot)

    assert bot.messages == [] and bot.photos == []
    assert "ngawur" in message.answers[0] and "/laporan makan" in message.answers[0]


async def test_a_month_with_no_spend_has_no_buttons(
    session: AsyncSession, household: Household, fake_chart: None
) -> None:
    bot = FakeBot()
    await _laporan(session, household, "2026-01", bot)
    assert bot.messages[0]["reply_markup"] is None


async def test_pressing_a_category_button_and_going_back(
    session: AsyncSession, household: Household, owner: User, account: Account, fake_chart: None
) -> None:
    await _seed(session, household, owner, account)
    bot = FakeBot()
    chat = SimpleNamespace(id=-100777, type="group")

    class FakeCallback:
        def __init__(self, data: str) -> None:
            self.data = data
            self.message = SimpleNamespace(chat=chat)

        async def answer(self, *_: Any, **__: Any) -> None:
            return None

    # aiogram's isinstance(callback.message, Message) check needs a real Message type here
    from aiogram.types import Chat, Message

    def real_message() -> Message:
        return Message(
            message_id=1, date=NOW, chat=Chat(id=-100777, type="group", title="Keluarga")
        )

    for data in ("rep:c:makan:202612", "rep:o:202612"):
        callback = FakeCallback(data)
        callback.message = real_message()  # type: ignore[assignment]
        await handler.report_drill_down(
            callback,  # type: ignore[arg-type]
            session,
            household,
            _settings(),
            bot,  # type: ignore[arg-type]
        )

    assert "Toko / barang teratas" in bot.messages[0]["text"]
    assert "Per kategori" in bot.messages[1]["text"]  # back to the overview

    # a malformed button is ignored silently
    before = len(bot.messages)
    junk = FakeCallback("rep:c:makan:oops")
    junk.message = real_message()  # type: ignore[assignment]
    await handler.report_drill_down(junk, session, household, _settings(), bot)  # type: ignore[arg-type]
    assert len(bot.messages) == before
