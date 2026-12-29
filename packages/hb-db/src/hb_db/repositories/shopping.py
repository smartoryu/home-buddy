"""Shopping-list sessions and their items.

A household has at most one open session (a partial unique index enforces it). Items can be
added, softly removed (``removed_at``) and priced at any time; finishing a session produces one
transaction whose lines are the bought items.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import ShoppingSessionStatus, utcnow
from hb_db.models import ShoppingItem, ShoppingSession


async def get_open_session(session: AsyncSession, household_id: UUID) -> ShoppingSession | None:
    result = await session.execute(
        select(ShoppingSession).where(
            ShoppingSession.household_id == household_id,
            ShoppingSession.status == ShoppingSessionStatus.OPEN,
        )
    )
    return result.scalar_one_or_none()


async def get_session(session: AsyncSession, session_id: UUID) -> ShoppingSession | None:
    return await session.get(ShoppingSession, session_id)


async def get_item(session: AsyncSession, item_id: UUID) -> ShoppingItem | None:
    return await session.get(ShoppingItem, item_id)


async def open_session_by_message(
    session: AsyncSession, *, chat_id: int, message_id: int
) -> ShoppingSession | None:
    """The open list whose message is ``message_id`` in ``chat_id`` (a price reply)."""
    result = await session.execute(
        select(ShoppingSession).where(
            ShoppingSession.chat_id == chat_id,
            ShoppingSession.message_id == message_id,
            ShoppingSession.status == ShoppingSessionStatus.OPEN,
        )
    )
    return result.scalar_one_or_none()


async def open_session(
    session: AsyncSession,
    *,
    household_id: UUID,
    opened_by: UUID | None,
    chat_id: int | None = None,
) -> ShoppingSession:
    """Return the open session, creating it if there is none."""
    existing = await get_open_session(session, household_id)
    if existing is not None:
        return existing
    row = ShoppingSession(
        household_id=household_id,
        status=ShoppingSessionStatus.OPEN,
        opened_by=opened_by,
        chat_id=chat_id,
    )
    session.add(row)
    await session.flush()
    return row


async def items_of(
    session: AsyncSession, session_id: UUID, *, include_removed: bool = False
) -> list[ShoppingItem]:
    statement = select(ShoppingItem).where(ShoppingItem.session_id == session_id)
    if not include_removed:
        statement = statement.where(ShoppingItem.removed_at.is_(None))
    result = await session.execute(
        statement.order_by(ShoppingItem.position, ShoppingItem.created_at)
    )
    return list(result.scalars())


async def add_item(
    session: AsyncSession,
    *,
    session_id: UUID,
    name: str,
    qty: Decimal = Decimal(1),
    added_by: UUID | None = None,
) -> ShoppingItem:
    cleaned = " ".join(name.split()).strip()[:120]
    if not cleaned:
        raise ValueError("item name is empty")
    existing = await items_of(session, session_id)
    position = (max((item.position for item in existing), default=0)) + 1
    item = ShoppingItem(
        session_id=session_id,
        name=cleaned,
        qty=qty if qty > 0 else Decimal(1),
        added_by=added_by,
        position=position,
    )
    session.add(item)
    await session.flush()
    return item


async def find_item_by_name(
    session: AsyncSession, session_id: UUID, name: str
) -> ShoppingItem | None:
    wanted = " ".join(name.split()).strip().lower()
    for item in await items_of(session, session_id):
        if item.name.lower() == wanted:
            return item
    return None


async def set_item_price(
    session: AsyncSession,
    item: ShoppingItem,
    *,
    unit_amount_minor: int,
    total_amount_minor: int | None = None,
    bought: bool = True,
) -> ShoppingItem:
    item.unit_amount_minor = unit_amount_minor
    item.total_amount_minor = (
        total_amount_minor if total_amount_minor is not None else int(item.qty) * unit_amount_minor
    )
    item.bought = bought
    session.add(item)
    await session.flush()
    return item


async def remove_item(session: AsyncSession, item: ShoppingItem) -> ShoppingItem:
    """Soft delete: the row stays for the record, the list stops showing it."""
    item.removed_at = utcnow()
    session.add(item)
    await session.flush()
    return item


async def set_message(
    session: AsyncSession, row: ShoppingSession, *, chat_id: int, message_id: int
) -> ShoppingSession:
    row.chat_id = chat_id
    row.message_id = message_id
    session.add(row)
    await session.flush()
    return row


async def close_session(
    session: AsyncSession,
    row: ShoppingSession,
    *,
    status: ShoppingSessionStatus = ShoppingSessionStatus.CLOSED,
    store: str | None = None,
    transaction_id: UUID | None = None,
) -> ShoppingSession:
    row.status = status
    row.closed_at = utcnow()
    row.store = (store or "").strip()[:120] or None
    row.transaction_id = transaction_id
    session.add(row)
    await session.flush()
    return row
