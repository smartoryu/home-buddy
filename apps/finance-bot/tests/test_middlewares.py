"""Middlewares: the membership gate and both rate limiters."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.middlewares import (
    ONBOARDING_HINT,
    AttemptLimiter,
    MemberMiddleware,
    RateLimitMiddleware,
)
from hb_db.repositories.households import bootstrap_household

JAKARTA = ZoneInfo("Asia/Jakarta")


class FakeMessage:
    def __init__(self, text: str, user_id: int) -> None:
        self.text = text
        self.from_user = SimpleNamespace(id=user_id, first_name="Ayu", username="ayu")
        self.answers: list[str] = []

    async def answer(self, text: str, **_: Any) -> None:
        self.answers.append(text)


class FakeState:
    def __init__(self, value: str | None) -> None:
        self.value = value

    async def get_state(self) -> str | None:
        return self.value


async def _run(middleware: Any, event: Any, data: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    called: dict[str, bool] = {}

    async def handler(_event: Any, _data: dict[str, Any]) -> str:
        called["yes"] = True
        return "handled"

    await middleware(handler, event, data)
    return called.get("yes", False), data


async def test_unregistered_user_is_stopped_with_a_hint(session: AsyncSession) -> None:
    event = FakeMessage("makan 45rb", user_id=999)
    called, _ = await _run(MemberMiddleware(), event, {"session": session})

    assert not called
    assert event.answers and event.answers[0] == ONBOARDING_HINT


async def test_unregistered_user_may_start_and_join(session: AsyncSession) -> None:
    for text in ("/start", "/join 123456", "/help"):
        event = FakeMessage(text, user_id=999)
        called, _ = await _run(MemberMiddleware(), event, {"session": session})
        assert called, text


async def test_active_fsm_state_lets_onboarding_text_through(session: AsyncSession) -> None:
    event = FakeMessage("Rumah Ayu", user_id=999)
    called, _ = await _run(
        MemberMiddleware(), event, {"session": session, "state": FakeState("Setup:waiting_name")}
    )
    assert called


async def test_registered_user_is_resolved(session: AsyncSession) -> None:
    household, owner = await bootstrap_household(
        session, telegram_id=4242, display_name="Ayu", household_name="Rumah Ayu"
    )
    event = FakeMessage("makan 45rb", user_id=4242)
    called, data = await _run(MemberMiddleware(), event, {"session": session})

    assert called
    assert data["user"] is not None and data["user"].id == owner.id
    assert data["household"] is not None and data["household"].id == household.id


def test_rate_limit_window() -> None:
    limiter = RateLimitMiddleware(max_events=2, window_seconds=60)

    assert limiter.allow(1, now=0.0)
    assert limiter.allow(1, now=1.0)
    assert not limiter.allow(1, now=2.0)
    assert limiter.allow(1, now=61.5)  # the first two slid out of the window
    assert limiter.allow(2, now=61.5)  # buckets are per user


async def test_rate_limit_blocks_the_handler() -> None:
    limiter = RateLimitMiddleware(max_events=1, window_seconds=60)
    event = FakeMessage("halo", user_id=7)

    called, _ = await _run(limiter, event, {})
    assert called

    blocked = FakeMessage("halo lagi", user_id=7)
    called, _ = await _run(limiter, blocked, {})
    assert not called
    assert blocked.answers and "Terlalu cepat" in blocked.answers[0]


def test_attempt_limiter_per_user_and_global() -> None:
    limiter = AttemptLimiter(per_user=2, global_limit=3, window_seconds=3600)

    assert limiter.allow(1, now=0)
    assert limiter.allow(1, now=1)
    assert not limiter.allow(1, now=2)  # per-user cap
    assert limiter.allow(2, now=3)
    assert not limiter.allow(3, now=4)  # global cap
    assert limiter.allow(3, now=3602)  # window slid


def test_attempt_limiter_separate_users_do_not_share_the_per_user_bucket() -> None:
    limiter = AttemptLimiter(per_user=1, global_limit=10, window_seconds=3600)
    assert limiter.allow(10, now=0)
    assert not limiter.allow(10, now=0)
    assert limiter.allow(11, now=0)
