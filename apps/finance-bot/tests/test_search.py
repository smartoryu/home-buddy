"""/cari: parsing the query and showing results with the Ubah buttons."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.handlers import search as handler
from finance_bot.services import search as service
from hb_core import MonthPeriod, format_amount
from hb_db.models import Account, Household, User
from hb_db.repositories import transactions as tx_repo
from hb_db.repositories.categories import resolve

JAKARTA = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 29, 10, 0, tzinfo=JAKARTA)


def test_parsing_text_amount_and_month_filters() -> None:
    query = service.parse_search_query("bensin", now=NOW)
    assert query.text == "bensin" and query.min_amount is None and query.period is None

    assert service.parse_search_query(">500rb", now=NOW).min_amount == 500_001
    assert service.parse_search_query(">=500rb", now=NOW).min_amount == 500_000
    assert service.parse_search_query("<50rb", now=NOW).max_amount == 49_999
    assert service.parse_search_query("<=50rb", now=NOW).max_amount == 50_000
    assert service.parse_search_query("> 500rb", now=NOW).min_amount == 500_001

    assert service.parse_search_query("oktober", now=NOW).period == MonthPeriod(2026, 10)
    assert service.parse_search_query("okt 2026", now=NOW).period == MonthPeriod(2026, 10)
    assert service.parse_search_query("2026-10", now=NOW).period == MonthPeriod(2026, 10)

    combined = service.parse_search_query("oktober >100rb kopi", now=NOW)
    assert combined.text == "kopi"
    assert combined.min_amount == 100_001
    assert combined.period == MonthPeriod(2026, 10)


def test_an_empty_query_and_a_bad_amount() -> None:
    assert service.parse_search_query("", now=NOW).is_empty
    with pytest.raises(service.SearchError):
        service.parse_search_query(">abc", now=NOW)
    with pytest.raises(service.SearchError):
        service.parse_search_query(">", now=NOW)


# --------------------------------------------------------------------------- handler


class FakeMessage:
    def __init__(
        self,
        text: str,
        *,
        chat_type: str = "group",
        chat_id: int = -1001234567,
        message_id: int = 800,
    ) -> None:
        self.text = text
        self.chat = SimpleNamespace(id=chat_id, type=chat_type)
        self.message_id = message_id
        self.answers: list[dict[str, Any]] = []

    async def answer(self, text: str, **kwargs: Any) -> None:
        self.answers.append({"text": text, **kwargs})


async def _cari(session: AsyncSession, household: Household, args: str | None) -> FakeMessage:
    message = FakeMessage(f"/cari {args or ''}")
    await handler.search_command(
        message,  # type: ignore[arg-type]
        SimpleNamespace(args=args),  # type: ignore[arg-type]
        session,
        household,
    )
    return message


async def _add(
    session: AsyncSession,
    household: Household,
    owner: User,
    account: Account,
    *,
    amount: int,
    when: datetime,
    merchant: str | None = "Warung",
) -> None:
    category = await resolve(session, household.id, "makan")
    await tx_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=owner.id,
        account_id=account.id,
        category_id=category.id,
        amount_minor=amount,
        currency="IDR",
        occurred_at=when,
        merchant=merchant,
    )


async def test_without_arguments_it_shows_the_examples(
    session: AsyncSession, household: Household
) -> None:
    message = await _cari(session, household, None)
    assert "/cari bensin" in message.answers[0]["text"]
    assert message.answers[0]["reply_to_message_id"] == 800  # threaded in a group


async def test_text_amount_and_month_filters_work_together(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    await _add(
        session,
        household,
        owner,
        account,
        amount=200_000,
        when=datetime(2026, 10, 2, 12, tzinfo=JAKARTA),
        merchant="Bensin mobil",
    )
    await _add(
        session,
        household,
        owner,
        account,
        amount=45_000,
        when=datetime(2026, 10, 3, 12, tzinfo=JAKARTA),
        merchant="Sate taichan",
    )
    await _add(
        session,
        household,
        owner,
        account,
        amount=600_000,
        when=datetime(2026, 11, 1, 12, tzinfo=JAKARTA),
        merchant="Bensin kapal",
    )

    hit = await _cari(session, household, "bensin")
    text = hit.answers[0]["text"]
    assert "Bensin mobil" in text and "Bensin kapal" in text
    assert "Total 2 transaksi" in text and format_amount(800_000) in text
    assert "ketuk" in text.lower()

    buttons = hit.answers[0]["reply_markup"].inline_keyboard
    assert len(buttons) == 2
    assert all(row[0].callback_data.startswith("t:edit:") for row in buttons)

    filtered = await _cari(session, household, "oktober >100rb bensin")
    text = filtered.answers[0]["text"]
    assert "Bensin mobil" in text and "Bensin kapal" not in text
    assert "Total 1 transaksi" in text

    big = await _cari(session, household, ">500rb")
    assert "Bensin kapal" in big.answers[0]["text"] and "Sate taichan" not in big.answers[0]["text"]


async def test_no_match_says_so_and_shows_the_examples(
    session: AsyncSession, household: Household
) -> None:
    message = await _cari(session, household, "tidak-ada")
    text = message.answers[0]["text"]
    assert "Tidak ada transaksi" in text and "/cari bensin" in text
    assert "reply_markup" not in message.answers[0]


async def test_a_bad_filter_is_reported(session: AsyncSession, household: Household) -> None:
    message = await _cari(session, household, ">abc")
    assert "⚠️" in message.answers[0]["text"]


async def test_results_are_capped_but_the_total_counts_every_match(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    for day in range(1, 18):
        await _add(
            session,
            household,
            owner,
            account,
            amount=10_000 * day,
            when=datetime(2026, 12, day, 12, tzinfo=JAKARTA),
            merchant="Kopi",
        )
    message = await _cari(session, household, "kopi")
    reply = message.answers[0]
    text = reply["text"]
    assert "Menampilkan 15 terbaru dari 17" in text
    assert "Total 17 transaksi" in text
    assert format_amount(sum(10_000 * d for d in range(1, 18))) in text
    assert len(reply["reply_markup"].inline_keyboard) == 15
