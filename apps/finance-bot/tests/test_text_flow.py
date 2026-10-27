"""Text expenses: the AI path, and the deterministic path that survives an outage."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.services import ledger
from finance_bot.services.text import (
    TextParseError,
    draft_from_text,
    fallback_extraction,
)
from hb_ai.router import Attempt, Extraction, ExtractionFailed
from hb_core import CategoryKind, ExtractedTransaction
from hb_db.models import Household, User

JAKARTA = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 10, 27, 13, 0, tzinfo=JAKARTA)


def test_fallback_reads_an_indonesian_sentence() -> None:
    tx = fallback_extraction("makan siang 45rb di sate taichan", now=NOW)

    assert tx is not None
    assert tx.amount == 45_000
    assert tx.category_slug == "makan"
    assert tx.confidence == 0.45
    assert tx.note and "sate taichan" in tx.note
    assert tx.needs_review  # always, by design


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("bensin 100.000", 100_000),
        ("belanja Rp 45.000 di indomaret", 45_000),
        ("kopi 25k", 25_000),
        ("jajan 1,5jt", 1_500_000),
    ],
)
def test_fallback_amount_variants(text: str, amount: int) -> None:
    tx = fallback_extraction(text, now=NOW)
    assert tx is not None and tx.amount == amount


def test_fallback_detects_income() -> None:
    tx = fallback_extraction("gajian 8jt", now=NOW)
    assert tx is not None
    assert tx.kind is CategoryKind.INCOME
    assert tx.category_slug == "gaji"


def test_fallback_returns_none_without_a_number() -> None:
    assert fallback_extraction("makan siang tadi enak", now=NOW) is None
    assert fallback_extraction("", now=NOW) is None


class StubRouter:
    def __init__(
        self, *, result: ExtractedTransaction | None = None, error: Exception | None = None
    ) -> None:
        self.result = result
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def run(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        data = self.result or ExtractedTransaction(amount=1, confidence=0.9)
        return Extraction(
            data=data,
            provider="stub",
            model="stub-1",
            attempts=[Attempt(provider="stub", model="stub-1", ok=True)],
        )


async def test_ai_path_is_preferred(
    session: AsyncSession, household: Household, owner: User
) -> None:
    ai = StubRouter(result=ExtractedTransaction(amount=52_000, merchant="Sate", confidence=0.88))
    result = await draft_from_text(
        session,
        user=owner,
        household=household,
        chat_id=1,
        text="tadi makan sate 52rb",
        ai_router=ai,
        now=NOW,
    )

    assert not result.used_fallback
    assert result.extraction is not None
    payload = ledger.payload_of(result.draft)
    assert payload.extracted.amount == 52_000
    assert payload.extracted_by == "stub:stub-1"
    assert payload.source.value == "text"
    assert ai.calls and ai.calls[0]["vision"] is False


async def test_ai_failure_falls_back_instead_of_losing_the_expense(
    session: AsyncSession, household: Household, owner: User
) -> None:
    ai = StubRouter(error=ExtractionFailed([]))
    result = await draft_from_text(
        session,
        user=owner,
        household=household,
        chat_id=1,
        text="parkir 5rb",
        ai_router=ai,
        now=NOW,
    )

    assert result.used_fallback
    payload = ledger.payload_of(result.draft)
    assert payload.extracted.amount == 5_000
    assert payload.extracted_by == "fallback"


async def test_no_ai_and_no_number_asks_for_one(
    session: AsyncSession, household: Household, owner: User
) -> None:
    with pytest.raises(TextParseError, match="belum menemukan nominalnya"):
        await draft_from_text(
            session,
            user=owner,
            household=household,
            chat_id=1,
            text="makan siang tadi",
            ai_router=None,
            now=NOW,
        )


async def test_ai_down_and_no_number_says_so(
    session: AsyncSession, household: Household, owner: User
) -> None:
    ai = StubRouter(error=ExtractionFailed([]))
    with pytest.raises(TextParseError, match="sedang tidak bisa dihubungi"):
        await draft_from_text(
            session,
            user=owner,
            household=household,
            chat_id=1,
            text="makan siang tadi",
            ai_router=ai,
            now=NOW,
        )
