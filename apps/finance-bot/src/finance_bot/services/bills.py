"""Recurring bills: due dates, "/tagihan tambah" parsing, and recording a payment."""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time

from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import (
    AmountParseError,
    MonthPeriod,
    TransactionSource,
    format_amount,
    human_date,
    parse_amount,
    tz,
)
from hb_db.models import Household, RecurringBill, User
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.households import default_account
from hb_db.repositories.views import TransactionView


class BillError(Exception):
    """A bill problem the user can fix, with a message meant for them."""


@dataclass(frozen=True, slots=True)
class NewBill:
    name: str
    amount_minor: int
    day_of_month: int


def parse_bill_add(args: str, *, currency: str = "IDR") -> NewBill:
    """``listrik 450rb tgl 20`` → name, amount, day. Raises :class:`BillError` with a hint."""
    text = " ".join(args.split()).strip()
    if not text:
        raise BillError("Formatnya: <code>/tagihan tambah listrik 450rb tgl 20</code>")

    import re

    match = re.search(r"\b(?:tgl\.?|tanggal)\s*(\d{1,2})\b", text, re.IGNORECASE)
    if match is None:
        raise BillError(
            "Tanggal jatuh temponya belum ada. Contoh: "
            "<code>/tagihan tambah listrik 450rb tgl 20</code>"
        )
    day = int(match.group(1))
    if not 1 <= day <= 31:
        raise BillError("Tanggal jatuh tempo harus 1–31.")
    rest = (text[: match.start()] + " " + text[match.end() :]).strip()

    amount: int | None = None
    name_tokens: list[str] = []
    tokens = rest.split()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        # "Rp 450.000" is one amount written as two words.
        if token.lower().rstrip(".") in {"rp", "idr"} and index + 1 < len(tokens):
            try:
                amount = parse_amount(f"{token} {tokens[index + 1]}", currency=currency)
                index += 2
                continue
            except AmountParseError:
                pass
        try:
            amount = parse_amount(token, currency=currency)
            index += 1
            continue
        except AmountParseError:
            name_tokens.append(token)
            index += 1

    name = " ".join(name_tokens).strip()
    if not name:
        raise BillError(
            "Nama tagihannya belum ada. Contoh: <code>/tagihan tambah listrik 450rb tgl 20</code>"
        )
    if amount is None or amount <= 0:
        raise BillError(
            "Nominalnya belum kebaca. Contoh: <code>/tagihan tambah listrik 450rb tgl 20</code>"
        )
    return NewBill(name=name[:80], amount_minor=amount, day_of_month=day)


def due_date(bill: RecurringBill, year: int, month: int) -> date:
    """The bill's day in that month, clamped to the last day (31 → 28/29/30 as needed)."""
    day = min(bill.day_of_month, monthrange(year, month)[1])
    return date(year, month, day)


def next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def upcoming_due(bill: RecurringBill, today: date) -> date:
    """The next due date on or after ``today``."""
    this_month = due_date(bill, today.year, today.month)
    if this_month >= today:
        return this_month
    year, month = next_month(today.year, today.month)
    return due_date(bill, year, month)


async def is_paid(
    session: AsyncSession, household: Household, bill: RecurringBill, due: date
) -> bool:
    """Paid for the month of ``due``: a confirmed transaction linked to this bill in that month."""
    start, end = MonthPeriod(due.year, due.month).bounds_utc(household.timezone)
    paid = await transactions_repo.bill_paid_between(
        session, household.id, bill.id, start=start, end=end
    )
    return bool(paid)


async def record_payment(
    session: AsyncSession,
    *,
    bill: RecurringBill,
    user: User,
    household: Household,
    due: date,
    amount_minor: int | None = None,
) -> TransactionView:
    """Record the bill's payment once for that month, as the member who tapped."""
    if await is_paid(session, household, bill, due):
        raise BillError(f"Tagihan <b>{bill.name}</b> bulan ini sudah tercatat.")
    amount = amount_minor if amount_minor is not None else bill.amount_minor
    if amount <= 0:
        raise BillError("Nominalnya harus lebih dari nol.")
    account = await default_account(session, user)
    occurred_at = datetime.combine(due, time(12, 0), tzinfo=tz(household.timezone))
    transaction = await transactions_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=user.id,
        account_id=account.id,
        category_id=bill.category_id,
        amount_minor=amount,
        currency=household.currency,
        occurred_at=occurred_at,
        merchant=bill.name,
        note=f"Tagihan {bill.name}",
        source=TransactionSource.MANUAL,
        recurring_bill_id=bill.id,
    )
    return await transactions_repo.to_view(session, transaction)


def reminder_text(bill: RecurringBill, due: date, *, offset: str, currency: str = "IDR") -> str:
    when = "besok" if offset == "d-1" else "hari ini"
    return (
        f"🧾 <b>{bill.name}</b> ±{format_amount(bill.amount_minor, currency)} "
        f"jatuh tempo <b>{when}</b> ({human_date(due)}).\n\n"
        "Sudah dibayar? Ketuk <b>Sudah dibayar</b>. Nominalnya beda? Ketuk <b>Nominal lain</b>."
    )


def listing_line(bill: RecurringBill, due: date, *, paid: bool, currency: str = "IDR") -> str:
    status = "✅ sudah tercatat" if paid else f"jatuh tempo {human_date(due)}"
    return (
        f"• <b>{bill.name}</b> — {format_amount(bill.amount_minor, currency)} · "
        f"tiap tgl {bill.day_of_month} · {status}"
    )


def due_from_callback(raw: str) -> date | None:
    """``20261220`` as sent in a callback → date."""
    try:
        parsed = date(int(raw[0:4]), int(raw[4:6]), int(raw[6:8]))
    except (ValueError, IndexError):
        return None
    return parsed
