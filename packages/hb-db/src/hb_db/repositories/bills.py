"""Recurring bills: list, add, remove, and the reminders' queries."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hb_db.models import RecurringBill


class BillError(Exception):
    """A bill that cannot be created as asked, with a message the user can act on."""


def _clean_name(name: str) -> str:
    cleaned = " ".join(name.split()).strip()
    if not cleaned:
        raise BillError("Nama tagihan tidak boleh kosong.")
    return cleaned[:80]


async def list_bills(
    session: AsyncSession, household_id: UUID, *, active_only: bool = True
) -> list[RecurringBill]:
    statement = select(RecurringBill).where(RecurringBill.household_id == household_id)
    if active_only:
        statement = statement.where(RecurringBill.active.is_(True))
    result = await session.execute(
        statement.order_by(RecurringBill.day_of_month, RecurringBill.name)
    )
    return list(result.scalars())


async def create_bill(
    session: AsyncSession,
    *,
    household_id: UUID,
    name: str,
    amount_minor: int,
    category_id: UUID,
    day_of_month: int,
    created_by: UUID | None = None,
) -> RecurringBill:
    cleaned = _clean_name(name)
    if amount_minor <= 0:
        raise BillError("Nominal tagihan harus lebih dari nol.")
    if not 1 <= day_of_month <= 31:
        raise BillError("Tanggal jatuh tempo harus 1–31.")
    existing = await find_bill_by_name(session, household_id, cleaned)
    if existing is not None:
        raise BillError(
            f"Tagihan <b>{cleaned}</b> sudah ada. Hapus dulu dengan /tagihan hapus {cleaned}."
        )
    bill = RecurringBill(
        household_id=household_id,
        name=cleaned,
        amount_minor=amount_minor,
        category_id=category_id,
        day_of_month=day_of_month,
        created_by=created_by,
    )
    session.add(bill)
    await session.flush()
    return bill


async def get_bill(session: AsyncSession, bill_id: UUID) -> RecurringBill | None:
    return await session.get(RecurringBill, bill_id)


async def find_bill_by_name(
    session: AsyncSession, household_id: UUID, name: str
) -> RecurringBill | None:
    """Active bill whose name matches, case-insensitive."""
    wanted = " ".join(name.split()).strip().lower()
    if not wanted:
        return None
    for bill in await list_bills(session, household_id):
        if bill.name.lower() == wanted:
            return bill
    return None


async def delete_bill(session: AsyncSession, bill: RecurringBill) -> None:
    await session.delete(bill)
    await session.flush()
