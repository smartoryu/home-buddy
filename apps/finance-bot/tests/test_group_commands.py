"""/hubungkan and /lepas, and onboarding staying in private chat."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.handlers import household as household_handlers
from hb_db.models import Household, User
from hb_db.repositories import households as repo

GROUP = "group"


class FakeMessage:
    def __init__(
        self, text: str, user_id: int, *, chat_type: str = GROUP, chat_id: int = -100555
    ) -> None:
        self.text = text
        self.chat = SimpleNamespace(id=chat_id, type=chat_type)
        self.from_user = SimpleNamespace(
            id=user_id, first_name="Ayu", last_name=None, username="ayu"
        )
        self.answers: list[tuple[str, Any]] = []

    async def answer(self, text: str, reply_markup: Any = None, **_: Any) -> None:
        self.answers.append((text, reply_markup))


class FakeState:
    def __init__(self) -> None:
        self.value: str | None = None
        self.cleared = False

    async def clear(self) -> None:
        self.cleared = True
        self.value = None

    async def set_state(self, value: Any) -> None:
        self.value = value

    async def get_state(self) -> str | None:
        return self.value


class FakeBot:
    async def me(self) -> SimpleNamespace:
        return SimpleNamespace(username="homebuddy_fina_bot")


# --------------------------------------------------------------------------- onboarding is private


async def test_start_in_a_group_only_points_at_the_private_chat(session: AsyncSession) -> None:
    state = FakeState()
    message = FakeMessage("/start", 555000111)
    await household_handlers.start(
        message, state, session, user=None, household=None, bot_instance=FakeBot()
    )

    text, markup = message.answers[0]
    assert "pribadi" in text and state.cleared and state.value is None
    url = markup.inline_keyboard[0][0].url
    assert url == "https://t.me/homebuddy_fina_bot"


async def test_join_in_a_group_is_refused_politely(session: AsyncSession) -> None:
    from finance_bot.middlewares import AttemptLimiter

    message = FakeMessage("/join 123456", 555000111)
    await household_handlers.join(
        message,
        SimpleNamespace(args="123456"),  # type: ignore[arg-type]
        session,
        user=None,
        limiter=AttemptLimiter(),
        state=FakeState(),  # type: ignore[arg-type]
        bot_instance=FakeBot(),
    )
    text, markup = message.answers[0]
    assert "chat pribadi" in text and markup is not None


async def test_invite_in_a_group_is_refused_politely(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = FakeMessage("/invite", owner.telegram_id)
    await household_handlers.invite(
        message, session, user=owner, household=household, bot_instance=FakeBot()
    )
    assert "chat pribadi" in message.answers[0][0]
    assert await repo_exists_invite(session, household) is False


async def repo_exists_invite(session: AsyncSession, household: Household) -> bool:
    from sqlalchemy import func, select

    from hb_db.models import HouseholdInvite

    result = await session.execute(
        select(func.count())
        .select_from(HouseholdInvite)
        .where(HouseholdInvite.household_id == household.id)
    )
    return int(result.scalar_one()) > 0


async def test_the_private_flow_is_unchanged(session: AsyncSession) -> None:
    state = FakeState()
    message = FakeMessage("/start", 555000111, chat_type="private", chat_id=555000111)
    await household_handlers.start(
        message, state, session, user=None, household=None, bot_instance=FakeBot()
    )
    # Setup starts as before in a private chat.
    assert state.value is not None and "nama rumah" in message.answers[0][0].lower()


# --------------------------------------------------------------------------- /hubungkan


async def test_the_owner_links_the_group(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = FakeMessage("/hubungkan", owner.telegram_id, chat_id=-100888)
    await household_handlers.link_group(message, session, user=owner, household=None)

    assert household.group_chat_id == -100888
    assert "terhubung" in message.answers[0][0]
    assert "catat" in message.answers[0][0]


async def test_a_member_who_is_not_owner_cannot_link(
    session: AsyncSession, household: Household
) -> None:
    member = await repo.create_member(
        session, household_id=household.id, telegram_id=4444, display_name="Budi"
    )
    message = FakeMessage("/hubungkan", 4444, chat_id=-100889)
    await household_handlers.link_group(message, session, user=member, household=None)

    assert household.group_chat_id is None
    assert "pemilik" in message.answers[0][0]


async def test_linking_in_a_private_chat_is_refused(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = FakeMessage("/hubungkan", owner.telegram_id, chat_type="private", chat_id=1)
    await household_handlers.link_group(message, session, user=owner, household=household)

    assert household.group_chat_id is None
    assert "grup" in message.answers[0][0].lower()


async def test_a_group_already_linked_to_another_household_is_refused(
    session: AsyncSession, household: Household, owner: User
) -> None:
    await repo.link_group(session, household, -100777)
    other, other_owner = await repo.bootstrap_household(
        session, telegram_id=2222, display_name="Budi", household_name="Rumah Budi"
    )
    message = FakeMessage("/hubungkan", other_owner.telegram_id, chat_id=-100777)
    await household_handlers.link_group(message, session, user=other_owner, household=None)

    assert other.group_chat_id is None
    assert "sudah terhubung ke rumah lain" in message.answers[0][0]
    assert household.group_chat_id == -100777


async def test_linking_again_says_it_is_already_linked(
    session: AsyncSession, household: Household, owner: User
) -> None:
    await repo.link_group(session, household, -100666)
    message = FakeMessage("/hubungkan", owner.telegram_id, chat_id=-100666)
    await household_handlers.link_group(message, session, user=owner, household=household)
    assert "sudah terhubung" in message.answers[0][0]


async def test_a_stranger_cannot_link_a_group(session: AsyncSession) -> None:
    message = FakeMessage("/hubungkan", 999, chat_id=-100444)
    await household_handlers.link_group(message, session, user=None, household=None)
    assert "belum terdaftar" in message.answers[0][0]


# --------------------------------------------------------------------------- /lepas


async def test_the_owner_unlinks_the_group(
    session: AsyncSession, household: Household, owner: User
) -> None:
    await repo.link_group(session, household, -100333)
    message = FakeMessage("/lepas", owner.telegram_id, chat_id=-100333)
    await household_handlers.unlink_group(message, session, user=owner, household=household)

    assert household.group_chat_id is None
    assert "dilepas" in message.answers[0][0]


async def test_a_member_cannot_unlink(session: AsyncSession, household: Household) -> None:
    await repo.link_group(session, household, -100222)
    member = await repo.create_member(
        session, household_id=household.id, telegram_id=3333, display_name="Budi"
    )
    message = FakeMessage("/lepas", 3333, chat_id=-100222)
    await household_handlers.unlink_group(message, session, user=member, household=household)

    assert household.group_chat_id == -100222
    assert "pemilik" in message.answers[0][0]


async def test_unlink_in_an_unlinked_group_says_so(session: AsyncSession) -> None:
    message = FakeMessage("/lepas", 999, chat_id=-100111)
    await household_handlers.unlink_group(message, session, user=None, household=None)
    assert "belum terhubung" in message.answers[0][0]


# --------------------------------------------------------------------------- onboarding vs commands


async def test_join_during_household_setup_joins_instead_of_becoming_a_name(
    session: AsyncSession, household: Household
) -> None:
    """/start then /join <code>: the command must join, not create a household named "/join ..."."""
    from finance_bot.middlewares import AttemptLimiter

    invite = await repo.create_invite(session, household_id=household.id)
    state = FakeState()
    state.value = "Setup:waiting_name"
    message = FakeMessage(f"/join {invite.code}", 77777, chat_type="private", chat_id=77777)

    await household_handlers.join(
        message,  # type: ignore[arg-type]
        SimpleNamespace(args=invite.code),  # type: ignore[arg-type]
        session,
        user=None,
        limiter=AttemptLimiter(),
        state=state,  # type: ignore[arg-type]
        bot_instance=FakeBot(),
    )

    assert state.value is None  # the half-done setup was abandoned
    joined = await repo.get_member_by_telegram_id(session, 77777)
    assert joined is not None and joined.household_id == household.id
    assert "Berhasil gabung" in message.answers[0][0]
    households = list((await session.execute(__import__("sqlalchemy").select(Household))).scalars())
    assert len(households) == 1  # nothing named "/join ..." was created


async def test_the_household_setup_handler_ignores_a_command(
    session: AsyncSession, household: Household
) -> None:
    """Belt and braces: even if the router let a command through, it is not a household name."""
    from finance_bot.config import Settings

    state = FakeState()
    state.value = "Setup:waiting_name"
    message = FakeMessage("/join 123456", 88888, chat_type="private", chat_id=88888)

    await household_handlers.create_household(
        message,  # type: ignore[arg-type]
        state,  # type: ignore[arg-type]
        session,
        user=None,
        settings=Settings(telegram_bot_token="x"),
        bot_instance=FakeBot(),
    )

    assert message.answers == []
    assert await repo.get_member_by_telegram_id(session, 88888) is None
    households = list((await session.execute(__import__("sqlalchemy").select(Household))).scalars())
    assert len(households) == 1
