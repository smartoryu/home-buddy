"""Prompt construction and the image/text entry points."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from hb_ai.extract import (
    ExtractionOptions,
    build_system_prompt,
    data_url,
    extract_receipt,
    extract_text,
)
from hb_ai.router import Attempt, Extraction
from hb_core import ExtractedTransaction

JAKARTA = ZoneInfo("Asia/Jakarta")


class StubRouter:
    """Captures what extract() sends, returns a canned validated object."""

    def __init__(self, data: ExtractedTransaction) -> None:
        self.data = data
        self.calls: list[dict[str, Any]] = []

    async def run(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return Extraction(
            data=self.data,
            provider="stub",
            model="stub-1",
            attempts=[Attempt(provider="stub", model="stub-1", ok=True)],
        )


def options() -> ExtractionOptions:
    return ExtractionOptions(
        now=datetime(2026, 10, 27, 13, 0, tzinfo=JAKARTA),
        timezone="Asia/Jakarta",
    )


def test_prompt_is_self_describing() -> None:
    prompt = build_system_prompt("receipt", options())

    assert "JSON" in prompt
    assert "`makan`" in prompt and "`lain-lain`" in prompt
    assert "27 Okt 2026" in prompt
    assert "Asia/Jakarta" in prompt
    assert "45.000" in prompt  # the wording that prevents "45.000" being sent as a number
    assert "$" not in prompt  # every placeholder was substituted


def test_text_prompt_handles_abbreviations_and_direction() -> None:
    prompt = build_system_prompt("text", options())

    assert "45rb" in prompt and "1,5jt" in prompt
    assert "income" in prompt
    assert "`gaji`" in prompt


def test_data_url_rejects_unknown_mime() -> None:
    url = data_url(b"\xff\xd8\xff", "application/pdf")
    assert url.startswith("data:image/jpeg;base64,")


async def test_extract_receipt_sends_an_image_and_requires_vision() -> None:
    tx = ExtractedTransaction(amount=45_000, confidence=0.9)
    router = StubRouter(tx)

    result = await extract_receipt(router, b"\xff\xd8\xff", mime="image/jpeg", options=options())

    call = router.calls[0]
    assert call["capability"] == "vision.receipt"
    assert call["vision"] is True
    assert call["schema"] is ExtractedTransaction

    user = call["messages"][1]["content"]
    assert user[0]["type"] == "text"
    assert user[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert result.provider == "stub"


async def test_extract_text_sends_a_plain_sentence() -> None:
    tx = ExtractedTransaction(amount=25_000, confidence=0.9)
    router = StubRouter(tx)

    result = await extract_text(router, "kopi 25rb", options=options())

    call = router.calls[0]
    assert call["vision"] is False
    assert call["messages"][1] == {"role": "user", "content": "kopi 25rb"}
    assert result.data.amount == 25_000


async def test_missing_date_is_filled_from_the_clock() -> None:
    tx = ExtractedTransaction(amount=10_000, occurred_at=None, confidence=0.9)
    router = StubRouter(tx)

    result = await extract_text(router, "parkir 10rb", options=options())

    assert result.data.occurred_at is not None
    assert result.data.occurred_at.year == 2026


async def test_post_checks_lower_confidence_on_a_bad_item_sum() -> None:
    tx = ExtractedTransaction.model_validate(
        {
            "amount": 45_000,
            "items": [{"name": "Sate", "total_amount": 25_000}],
            "confidence": 0.95,
        }
    )
    router = StubRouter(tx)

    result = await extract_text(router, "sate 45rb", options=options())

    assert result.data.confidence == 0.45
    assert result.data.needs_review
