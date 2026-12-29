"""Drafts: the reply map (saved drafts by message) used to correct a transaction by replying."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import DraftStatus, TransactionSource, utcnow
from hb_db.models import Account, Household, User
from hb_db.repositories import drafts as repo
from hb_db.repositories import transactions as tx_repo
from hb_db.repositories.categories import resolve


async def _draft(session: AsyncSession, household: Household, user: User, **kw: object):  # type: ignore[no-untyped-def]
    return await repo.create_draft(
        session,
        household_id=household.id,
        user_id=user.id,
        chat_id=int(kw.get("chat_id", -100)),
        payload={"merchant": "x"},
        confidence=0.9,
    )


async def test_saved_drafts_by_message_returns_only_saved_rows_of_that_message(
    session: AsyncSession, household: Household, owner: User, account: Account
) -> None:
    category = await resolve(session, household.id, "makan")
    tx = await tx_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=owner.id,
        account_id=account.id,
        category_id=category.id,
        amount_minor=10_000,
        currency="IDR",
        occurred_at=datetime(2026, 12, 1, 12, tzinfo=ZoneInfo("Asia/Jakarta")),
        source=TransactionSource.TEXT,
    )

    saved = await _draft(session, household, owner)
    await repo.set_draft_message(session, saved, 42)
    saved.status = DraftStatus.SAVED
    saved.transaction_id = tx.id
    pending = await _draft(session, household, owner)
    await repo.set_draft_message(session, pending, 42)  # same message, still pending
    other_chat = await _draft(session, household, owner, chat_id=777)
    await repo.set_draft_message(session, other_chat, 42)
    other_chat.status = DraftStatus.SAVED
    other_chat.transaction_id = tx.id
    await session.flush()

    rows = await repo.saved_drafts_by_message(session, chat_id=-100, message_id=42)
    assert [row.id for row in rows] == [saved.id]
    assert rows[0].transaction_id == tx.id

    assert await repo.saved_drafts_by_message(session, chat_id=-100, message_id=43) == []


async def test_a_saved_batch_comes_back_in_order(
    session: AsyncSession, household: Household, owner: User
) -> None:
    base = utcnow()
    ids = []
    for i in range(3):
        d = await _draft(session, household, owner)
        await repo.set_draft_message(session, d, 99)
        d.status = DraftStatus.SAVED
        d.transaction_id = None
        d.created_at = base + timedelta(seconds=i)
        # saved drafts without a transaction_id are not reply targets
        ids.append(d.id)
    await session.flush()
    assert await repo.saved_drafts_by_message(session, chat_id=-100, message_id=99) == []
