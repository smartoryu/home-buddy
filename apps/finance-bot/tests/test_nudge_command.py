"""The /pengingat switch for the 20:00 daily nudge."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.handlers import household as handlers
from hb_db.models import Household, User


class FakeMessage:
    def __init__(self, chat_type: str = "group") -> None:
        self.chat = SimpleNamespace(id=-100555, type=chat_type)
        self.message_id = 850
        self.answers: list[dict[str, Any]] = []

    async def answer(self, text: str, **kwargs: Any) -> None:
        self.answers.append({"text": text, **kwargs})


async def _run(session: AsyncSession, household: Household | None, args: str | None) -> FakeMessage:
    message = FakeMessage()
    await handlers.nudge_switch(
        message,  # type: ignore[arg-type]
        SimpleNamespace(args=args),  # type: ignore[arg-type]
        session,
        household,
    )
    return message


async def test_shows_the_current_state(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = await _run(session, household, None)
    text = message.answers[0]["text"]
    assert "nyala" in text and "/pengingat mati" in text
    assert message.answers[0]["reply_to_message_id"] == 850  # threaded in a group


async def test_mati_and_nyala_toggle_the_household_flag(
    session: AsyncSession, household: Household, owner: User
) -> None:
    off = await _run(session, household, "MATI")
    assert household.daily_nudge is False and "dimatikan" in off.answers[0]["text"]

    status = await _run(session, household, None)
    assert "mati" in status.answers[0]["text"]

    on = await _run(session, household, "nyala")
    assert household.daily_nudge is True and "dinyalakan" in on.answers[0]["text"]


async def test_an_unknown_argument_shows_the_format(
    session: AsyncSession, household: Household
) -> None:
    message = await _run(session, household, "kadang-kadang")
    assert "/pengingat nyala" in message.answers[0]["text"]
    assert household.daily_nudge is True


async def test_without_a_household_it_points_at_start(session: AsyncSession) -> None:
    message = await _run(session, None, "mati")
    assert "/start" in message.answers[0]["text"]
