"""Group chat: the 'catat' trigger, threaded replies, and private chat left exactly as it was."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.handlers import transactions as handler
from finance_bot.services import ledger
from hb_db.models import Draft, Household, User

GROUP_CHAT = -1001234567
MESSAGE_ID = 501


class FakeMessage:
    def __init__(
        self,
        text: str | None = None,
        *,
        caption: str | None = None,
        chat_type: str = "group",
        chat_id: int = GROUP_CHAT,
        message_id: int = MESSAGE_ID,
        user_id: int = 1,
        photos: list[Any] | None = None,
    ) -> None:
        self.text = text
        self.caption = caption
        self.message_id = message_id
        self.chat = SimpleNamespace(id=chat_id, type=chat_type)
        self.from_user = SimpleNamespace(
            id=user_id, first_name="Ayu", last_name=None, username="ayu"
        )
        self.photo = photos
        self.answers: list[dict[str, Any]] = []

    async def answer(self, text: str, **kwargs: Any) -> SimpleNamespace:
        self.answers.append({"text": text, **kwargs})
        return SimpleNamespace(message_id=len(self.answers), edit_text=self._noop)

    async def _noop(self, *_: Any, **__: Any) -> None:
        return None


async def _drafts(session: AsyncSession) -> list[Draft]:
    result = await session.execute(select(Draft).order_by(Draft.created_at, Draft.id))
    return list(result.scalars())


async def test_in_a_group_an_amount_without_catat_is_ignored(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = FakeMessage("makan siang 45rb di warteg")
    await handler.chat_expense(message, session, owner, household, None)  # type: ignore[arg-type]

    assert message.answers == []
    assert await _drafts(session) == []


async def test_in_a_group_a_plain_sentence_is_ignored(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = FakeMessage("sudah sampai belum?")
    await handler.chat_expense(message, session, owner, household, None)  # type: ignore[arg-type]
    assert message.answers == []
    assert await _drafts(session) == []


async def test_in_a_group_catat_and_an_amount_creates_a_threaded_draft(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = FakeMessage("catat makan siang 45rb di sate taichan")
    await handler.chat_expense(message, session, owner, household, None)  # type: ignore[arg-type]

    assert len(message.answers) == 1
    reply = message.answers[0]
    assert reply["reply_to_message_id"] == MESSAGE_ID
    assert reply["allow_sending_without_reply"] is True
    assert "Simpan" in reply["text"] and "45.000" in reply["text"]

    drafts = await _drafts(session)
    assert len(drafts) == 1
    payload = ledger.payload_of(drafts[0])
    assert payload.extracted.amount == 45_000
    assert drafts[0].chat_id == GROUP_CHAT
    # the trigger word is not part of what gets recorded
    assert "catat" not in (payload.extracted.note or "").lower()


async def test_in_a_group_catat_without_an_amount_gets_a_short_threaded_hint(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from finance_bot.handlers.transactions import GROUP_NEED_AMOUNT_HINT

    for text in ("catat makan siang", "catat", "catat saja"):
        message = FakeMessage(text)
        await handler.chat_expense(message, session, owner, household, None)  # type: ignore[arg-type]
        assert len(message.answers) == 1, text
        assert message.answers[0]["text"] == GROUP_NEED_AMOUNT_HINT
        assert message.answers[0]["reply_to_message_id"] == MESSAGE_ID
    assert await _drafts(session) == []


async def test_in_a_group_a_catat_batch_is_a_threaded_save_all(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = FakeMessage("catat 26 Oktober\nBubur 16rb\nBensin 200rb")
    await handler.chat_expense(message, session, owner, household, None)  # type: ignore[arg-type]

    assert len(message.answers) == 1
    reply = message.answers[0]
    assert "2 catatan" in reply["text"] and "Simpan semuanya" in reply["text"]
    assert reply["reply_to_message_id"] == MESSAGE_ID
    drafts = await _drafts(session)
    assert len(drafts) == 2 and len({d.batch_id for d in drafts}) == 1
    assert [ledger.payload_of(d).extracted.amount for d in drafts] == [16_000, 200_000]


async def test_in_private_chat_nothing_changed_no_trigger_needed(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = FakeMessage("makan siang 45rb", chat_type="private", chat_id=owner.telegram_id)
    await handler.chat_expense(message, session, owner, household, None)  # type: ignore[arg-type]

    assert len(message.answers) == 1
    assert "reply_to_message_id" not in message.answers[0]  # not threaded in private chat
    assert len(await _drafts(session)) == 1


async def test_private_chat_plain_text_without_amount_still_answers(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = FakeMessage("halo apa kabar", chat_type="private", chat_id=owner.telegram_id)
    await handler.chat_expense(message, session, owner, household, None)  # type: ignore[arg-type]

    assert len(message.answers) == 1 and "reply_to_message_id" not in message.answers[0]
    assert (
        "nominal" in message.answers[0]["text"].lower()
        or "ceritakan" in message.answers[0]["text"].lower()
    )


# --------------------------------------------------------------------------- photos


def _photo_message(**kw: Any) -> FakeMessage:
    return FakeMessage(photos=[SimpleNamespace(file_id="f", file_size=1000)], **kw)


async def test_a_group_photo_without_the_catat_caption_is_ignored(
    session: AsyncSession, household: Household, owner: User
) -> None:
    for caption in (None, "", "liburan keluarga", "catatan"):
        message = _photo_message(caption=caption)
        await handler.receipt_photo(
            message,
            session,
            owner,
            household,
            None,
            None,
            None,  # type: ignore[arg-type]
        )
        assert message.answers == [], caption


async def test_a_group_photo_with_catat_caption_is_handled_and_threaded(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from finance_bot.handlers.transactions import NO_AI_HINT

    message = _photo_message(caption="catat struk ini")
    await handler.receipt_photo(
        message,
        session,
        owner,
        household,
        None,
        None,
        None,  # type: ignore[arg-type]
    )

    assert len(message.answers) == 1
    assert message.answers[0]["text"] == NO_AI_HINT
    assert message.answers[0]["reply_to_message_id"] == MESSAGE_ID


async def test_a_private_photo_needs_no_caption(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from finance_bot.handlers.transactions import NO_AI_HINT

    message = _photo_message(caption=None, chat_type="private", chat_id=owner.telegram_id)
    await handler.receipt_photo(
        message,
        session,
        owner,
        household,
        None,
        None,
        None,  # type: ignore[arg-type]
    )

    assert len(message.answers) == 1 and message.answers[0]["text"] == NO_AI_HINT
    assert "reply_to_message_id" not in message.answers[0]
