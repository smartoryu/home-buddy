"""Multi-line, date-led messages become one draft per line and save as a batch."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.services import ledger
from finance_bot.services import text as text_service
from hb_core import MonthPeriod, format_amount
from hb_db.models import Draft, Household, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.households import create_member

JAKARTA = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 10, 27, 12, 0, tzinfo=JAKARTA)
MESSAGE = """26 Oktober
Bubur 16rb
Bensin 200rb
Ramen hakata 159rb"""


async def make_batch(
    session: AsyncSession, household: Household, user: User, text: str = MESSAGE
) -> tuple[object, list[Draft]]:
    batch = text_service.detect_batch(text, household=household, now=NOW)
    assert batch is not None
    batch_id, drafts = await ledger.create_batch_drafts(
        session, user=user, household=household, chat_id=1, batch=batch
    )
    return batch_id, drafts


async def test_detection_produces_three_entries() -> None:
    from hb_core.batch import parse_dated_batch

    batch = parse_dated_batch(MESSAGE, now=NOW)
    assert batch is not None
    assert batch.is_usable
    assert batch.occurred_on == date(2026, 10, 26)
    assert len(batch.entries) == 3


async def test_batch_drafts_share_a_batch_id_and_a_date(
    session: AsyncSession, household: Household, owner: User
) -> None:
    batch_id, drafts = await make_batch(session, household, owner)

    assert len(drafts) == 3
    assert {draft.batch_id for draft in drafts} == {batch_id}
    assert all(draft.status == "pending" for draft in drafts)

    payloads = [ledger.payload_of(draft) for draft in drafts]
    assert {payload.extracted.occurred_at.date() for payload in payloads} == {date(2026, 10, 26)}
    assert [payload.extracted.amount for payload in payloads] == [16_000, 200_000, 159_000]


async def test_batch_message_shows_every_line_and_one_total(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _batch_id, drafts = await make_batch(session, household, owner)
    text = ledger.batch_text(drafts, household=household)

    assert "26 Okt 2026" in text
    assert "3 catatan" in text
    assert "Bubur" in text and "Bensin" in text and "Ramen hakata" in text
    assert "Total" in text
    assert format_amount(375_000) in text
    assert "Simpan semuanya" in text


async def test_batch_message_mentions_skipped_lines(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _batch_id, drafts = await make_batch(
        session,
        household,
        owner,
        "26 Oktober\nBubur 16rb\nBensin 200rb\nTotal 216rb",
    )
    text = ledger.batch_text(drafts, household=household, skipped=("Total 216rb",))

    assert "1 baris dilewati" in text
    assert "Total 216rb" in text


async def test_saving_the_batch_writes_every_row_on_the_same_date(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _batch_id, drafts = await make_batch(session, household, owner)

    saved, problems = await ledger.save_batch(
        session, drafts=drafts, user=owner, household=household
    )

    assert problems == []
    assert len(saved) == 3
    assert {view.occurred_at.date() for view in saved} == {date(2026, 10, 26)}
    assert [view.amount_minor for view in saved] == [16_000, 200_000, 159_000]

    summary = await transactions_repo.summary(session, household.id, MonthPeriod(2026, 10))
    assert summary.expense_minor == 375_000
    assert summary.count == 3
    assert all(draft.status == "saved" for draft in drafts)


async def test_saving_twice_does_not_duplicate(
    session: AsyncSession, household: Household, owner: User
) -> None:
    batch_id, drafts = await make_batch(session, household, owner)
    await ledger.save_batch(session, drafts=drafts, user=owner, household=household)

    pending = await ledger.pending_batch(session, batch_id, household=household)  # type: ignore[arg-type]
    assert pending == []

    # Even if the caller holds stale objects, the per-draft guard refuses.
    again, problems = await ledger.save_batch(
        session, drafts=drafts, user=owner, household=household
    )
    assert again == []
    assert len(problems) == 3

    assert await transactions_repo.count_for_household(session, household.id) == 3


async def test_discarding_the_batch_writes_nothing(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _batch_id, drafts = await make_batch(session, household, owner)

    discarded = await ledger.discard_batch(session, drafts=drafts, user=owner)

    assert discarded == 3
    assert await transactions_repo.count_for_household(session, household.id) == 0
    assert all(draft.status == "discarded" for draft in drafts)


async def test_a_batch_is_scoped_to_its_household(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from hb_db.repositories.households import bootstrap_household

    batch_id, _drafts = await make_batch(session, household, owner)
    other, _ = await bootstrap_household(
        session, telegram_id=424242, display_name="Lain", household_name="Rumah Lain"
    )

    assert await ledger.pending_batch(session, batch_id, household=other) == []  # type: ignore[arg-type]
    assert len(await ledger.pending_batch(session, batch_id, household=household)) == 3  # type: ignore[arg-type]


async def test_another_member_cannot_save_the_batch(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _batch_id, drafts = await make_batch(session, household, owner)
    guest = await create_member(
        session, household_id=household.id, telegram_id=999, display_name="Budi"
    )

    saved, problems = await ledger.save_batch(
        session, drafts=drafts, user=guest, household=household
    )

    assert saved == []
    assert len(problems) == 3
    assert await transactions_repo.count_for_household(session, household.id) == 0


async def test_income_batch_saves_as_income(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _batch_id, drafts = await make_batch(
        session, household, owner, "26 Oktober\nGaji 8jt\nBonus 1jt"
    )
    await ledger.save_batch(session, drafts=drafts, user=owner, household=household)

    summary = await transactions_repo.summary(session, household.id, MonthPeriod(2026, 10))
    assert summary.income_minor == 9_000_000
    assert summary.expense_minor == 0


async def test_text_service_detect_batch_ignores_ordinary_messages(
    household: Household,
) -> None:
    assert text_service.detect_batch("makan siang 45rb", household=household) is None
    assert text_service.detect_batch(MESSAGE, household=household) is not None


async def test_batch_drafts_are_listed_by_batch_id(
    session: AsyncSession, household: Household, owner: User
) -> None:
    batch_id, drafts = await make_batch(session, household, owner)
    listed = await drafts_repo.list_batch(session, batch_id)  # type: ignore[arg-type]
    assert [draft.id for draft in listed] == [draft.id for draft in drafts]


class FakeMessage:
    """Just enough of aiogram's Message for the text handler."""

    def __init__(self, text: str) -> None:
        from types import SimpleNamespace

        self.text = text
        self.chat = SimpleNamespace(id=4242)
        self.replies: list[dict[str, object]] = []

    async def answer(self, text: str, **kwargs: object) -> object:
        from types import SimpleNamespace

        self.replies.append({"text": text, **kwargs})
        return SimpleNamespace(message_id=len(self.replies))


async def test_handler_wiring_creates_one_draft_per_line(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from finance_bot.handlers import transactions as handler

    message = FakeMessage(MESSAGE)
    await handler.chat_expense(  # type: ignore[arg-type]
        message, session, owner, household, None
    )

    assert len(message.replies) == 1
    reply = message.replies[0]
    assert "3 catatan" in str(reply["text"])
    assert "Simpan semuanya" in str(reply["text"])
    assert "reply_markup" in reply

    pending = await ledger.pending_batch(
        session,  # type: ignore[arg-type]
        await _batch_id_of(session),
        household=household,
    )
    assert len(pending) == 3


async def _batch_id_of(session: AsyncSession):  # type: ignore[no-untyped-def]
    from sqlalchemy import select

    result = await session.execute(select(Draft).where(Draft.batch_id.is_not(None)))
    draft = result.scalars().first()
    assert draft is not None and draft.batch_id is not None
    return draft.batch_id
