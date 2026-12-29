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
    def __init__(
        self, text: str, user_id: int, *, chat_type: str = "private", chat_id: int = 1
    ) -> None:
        self.text = text
        self.from_user = SimpleNamespace(id=user_id, first_name="Ayu", username="ayu")
        self.chat = SimpleNamespace(id=chat_id, type=chat_type)
        self.answers: list[str] = []

    async def answer(self, text: str, **_: Any) -> None:
        self.answers.append(text)


class FakeCallback:
    def __init__(self, data: str, user_id: int, *, chat_type: str, chat_id: int) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=user_id, first_name="Ayu", username="ayu")
        self.message = SimpleNamespace(chat=SimpleNamespace(id=chat_id, type=chat_type))
        self.answers: list[str] = []

    async def answer(self, text: str = "", **_: Any) -> None:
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


# --------------------------------------------------------------------------- groups


async def test_a_non_member_in_a_group_is_ignored_silently(session: AsyncSession) -> None:
    event = FakeMessage("halo semua", user_id=999, chat_type="group", chat_id=-1001)
    called, _ = await _run(MemberMiddleware(), event, {"session": session})

    assert not called and event.answers == []


async def test_an_unlinked_group_is_silent_for_plain_text(
    session: AsyncSession, household: Any
) -> None:
    event = FakeMessage("catat makan 45rb", user_id=555000111, chat_type="group", chat_id=-1002)
    called, _ = await _run(MemberMiddleware(), event, {"session": session})

    assert not called and event.answers == []


async def test_an_unlinked_group_answers_other_commands_with_the_hint(
    session: AsyncSession,
) -> None:
    from finance_bot.middlewares import UNLINKED_GROUP_HINT

    event = FakeMessage("/help", user_id=999, chat_type="supergroup", chat_id=-1003)
    called, _ = await _run(MemberMiddleware(), event, {"session": session})

    assert not called and event.answers == [UNLINKED_GROUP_HINT]


async def test_an_unlinked_group_lets_hubungkan_through(session: AsyncSession) -> None:
    _household, owner = await bootstrap_household(
        session, telegram_id=5151, display_name="Ayu", household_name="Rumah Ayu"
    )
    event = FakeMessage("/hubungkan", user_id=5151, chat_type="group", chat_id=-1004)
    called, data = await _run(MemberMiddleware(), event, {"session": session})

    assert called
    assert data["is_group"] is True
    assert data["user"] is not None and data["user"].id == owner.id
    assert data["household"] is None  # not linked yet: the handler links it


async def test_a_member_of_the_linked_household_passes_in_the_group(
    session: AsyncSession,
) -> None:
    from hb_db.repositories import households as repo

    household, owner = await bootstrap_household(
        session, telegram_id=6161, display_name="Ayu", household_name="Rumah Ayu"
    )
    await repo.link_group(session, household, -1005)

    event = FakeMessage("catat makan 45rb", user_id=6161, chat_type="group", chat_id=-1005)
    called, data = await _run(MemberMiddleware(), event, {"session": session})

    assert called
    assert data["user"] is not None and data["user"].id == owner.id
    assert data["household"] is not None and data["household"].id == household.id
    assert event.answers == []


async def test_a_member_of_another_household_is_ignored_in_the_linked_group(
    session: AsyncSession,
) -> None:
    from hb_db.repositories import households as repo

    household, _ = await bootstrap_household(
        session, telegram_id=7171, display_name="Ayu", household_name="Rumah Ayu"
    )
    await bootstrap_household(
        session, telegram_id=7272, display_name="Budi", household_name="Rumah Budi"
    )
    await repo.link_group(session, household, -1006)

    event = FakeMessage("catat makan 45rb", user_id=7272, chat_type="group", chat_id=-1006)
    called, data = await _run(MemberMiddleware(), event, {"session": session})

    assert not called and event.answers == []
    assert data["household"] is None


async def test_a_stranger_in_a_linked_group_is_ignored_silently(session: AsyncSession) -> None:
    from hb_db.repositories import households as repo

    household, _ = await bootstrap_household(
        session, telegram_id=8181, display_name="Ayu", household_name="Rumah Ayu"
    )
    await repo.link_group(session, household, -1007)

    event = FakeMessage("/start", user_id=999, chat_type="group", chat_id=-1007)
    called, _ = await _run(MemberMiddleware(), event, {"session": session})

    assert not called and event.answers == []


async def test_a_callback_from_a_non_member_in_a_group_is_ignored(
    session: AsyncSession,
) -> None:
    from hb_db.repositories import households as repo

    household, _ = await bootstrap_household(
        session, telegram_id=9191, display_name="Ayu", household_name="Rumah Ayu"
    )
    await repo.link_group(session, household, -1008)

    stranger = FakeCallback("d:save:abc", 999, chat_type="group", chat_id=-1008)
    called, _ = await _run(MemberMiddleware(), stranger, {"session": session})
    assert not called and stranger.answers == []

    unlinked = FakeCallback("d:save:abc", 9191, chat_type="group", chat_id=-1009)
    called, _ = await _run(MemberMiddleware(), unlinked, {"session": session})
    assert not called and unlinked.answers == []

    member = FakeCallback("report:now", 9191, chat_type="group", chat_id=-1008)
    called, data = await _run(MemberMiddleware(), member, {"session": session})
    assert called and data["household"] is not None


async def test_a_private_chat_still_sets_not_group(session: AsyncSession) -> None:
    event = FakeMessage("makan 45rb", user_id=999)
    called, data = await _run(MemberMiddleware(), event, {"session": session})
    assert not called and data["is_group"] is False
