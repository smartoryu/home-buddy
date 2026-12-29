"""Recurring bills: parsing, due dates, and the /tagihan commands with their buttons."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.handlers import bills as handlers
from finance_bot.services import bills as service
from hb_core import format_amount, utcnow
from hb_db.models import Household, RecurringBill, Transaction, User
from hb_db.repositories import bills as bills_repo
from hb_db.repositories.categories import resolve

JAKARTA = ZoneInfo("Asia/Jakarta")
GROUP_CHAT = -1001234567


# --------------------------------------------------------------------------- parsing and dates


def test_parse_bill_add_reads_name_amount_and_day() -> None:
    parsed = service.parse_bill_add("listrik 450rb tgl 20")
    assert parsed == service.NewBill(name="listrik", amount_minor=450_000, day_of_month=20)

    parsed = service.parse_bill_add("air pdam Rp 80.000 tanggal 5", currency="IDR")
    assert parsed.name == "air pdam" and parsed.amount_minor == 80_000 and parsed.day_of_month == 5

    parsed = service.parse_bill_add("internet 300.000 TGL. 1")
    assert parsed == service.NewBill(name="internet", amount_minor=300_000, day_of_month=1)


@pytest.mark.parametrize(
    ("args", "fragment"),
    [
        ("", "Formatnya"),
        ("listrik 450rb", "Tanggal"),
        ("listrik tgl 20", "Nominal"),
        ("450rb tgl 20", "Nama"),
        ("listrik 450rb tgl 40", "1–31"),
    ],
)
def test_parse_bill_add_explains_what_is_missing(args: str, fragment: str) -> None:
    with pytest.raises(service.BillError, match=fragment):
        service.parse_bill_add(args)


def test_due_dates_clamp_to_the_month_and_cross_the_year() -> None:
    bill = RecurringBill(name="x", amount_minor=1, category_id=None, day_of_month=31)  # type: ignore[arg-type]
    assert service.due_date(bill, 2027, 2) == date(2027, 2, 28)
    assert service.due_date(bill, 2028, 2) == date(2028, 2, 29)
    assert service.due_date(bill, 2026, 12) == date(2026, 12, 31)
    assert service.next_month(2026, 12) == (2027, 1)

    mid = RecurringBill(name="x", amount_minor=1, category_id=None, day_of_month=15)  # type: ignore[arg-type]
    assert service.upcoming_due(mid, date(2026, 12, 3)) == date(2026, 12, 15)
    assert service.upcoming_due(mid, date(2026, 12, 15)) == date(2026, 12, 15)
    assert service.upcoming_due(mid, date(2026, 12, 16)) == date(2027, 1, 15)


# --------------------------------------------------------------------------- services + db


async def _bill(
    session: AsyncSession, household: Household, owner: User, *, day: int = 20
) -> RecurringBill:
    category = await resolve(session, household.id, "tagihan")
    return await bills_repo.create_bill(
        session,
        household_id=household.id,
        name="Listrik",
        amount_minor=450_000,
        category_id=category.id,
        day_of_month=day,
        created_by=owner.id,
    )


async def test_record_payment_links_the_transaction_and_pays_the_month_once(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bill = await _bill(session, household, owner)
    due = date(2026, 12, 20)

    view = await service.record_payment(
        session, bill=bill, user=owner, household=household, due=due
    )

    assert view.amount_minor == 450_000
    assert view.merchant == "Listrik"
    assert view.occurred_at.astimezone(JAKARTA).date() == due
    tx = await session.get(Transaction, view.id)
    assert tx is not None and tx.recurring_bill_id == bill.id
    assert await service.is_paid(session, household, bill, due) is True

    with pytest.raises(service.BillError, match="sudah tercatat"):
        await service.record_payment(session, bill=bill, user=owner, household=household, due=due)

    # next month is a new obligation
    assert await service.is_paid(session, household, bill, date(2027, 1, 20)) is False


async def test_record_payment_accepts_a_different_amount(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bill = await _bill(session, household, owner)
    view = await service.record_payment(
        session,
        bill=bill,
        user=owner,
        household=household,
        due=date(2026, 12, 20),
        amount_minor=512_000,
    )
    assert view.amount_minor == 512_000


async def test_reminder_text_says_besok_or_hari_ini() -> None:
    bill = RecurringBill(name="Listrik", amount_minor=450_000, day_of_month=20)  # type: ignore[arg-type]
    due = date(2026, 12, 20)
    tomorrow = service.reminder_text(bill, due, offset="d-1")
    today = service.reminder_text(bill, due, offset="d0")
    assert "besok" in tomorrow and "20 Des 2026" in tomorrow and "Rp 450.000" in tomorrow
    assert "hari ini" in today and "Sudah dibayar" in today and "Nominal lain" in today


# --------------------------------------------------------------------------- handlers


class FakeMessage:
    def __init__(
        self,
        text: str = "",
        *,
        chat_type: str = "group",
        chat_id: int = GROUP_CHAT,
        message_id: int = 700,
    ) -> None:
        self.text = text
        self.chat = SimpleNamespace(id=chat_id, type=chat_type)
        self.message_id = message_id
        self.from_user = SimpleNamespace(id=1, is_bot=False, first_name="Ayu", username="ayu")
        self.answers: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []

    async def answer(self, text: str, **kwargs: Any) -> None:
        self.answers.append({"text": text, **kwargs})

    async def edit_text(self, text: str, **kwargs: Any) -> None:
        self.edits.append({"text": text, **kwargs})


class FakeCallback:
    def __init__(self, data: str, message: FakeMessage) -> None:
        self.data = data
        self.message = message
        self.answers: list[str] = []

    async def answer(self, text: str = "", **_: Any) -> None:
        self.answers.append(text)


class FakeState:
    def __init__(self) -> None:
        self.value: str | None = None
        self.data: dict[str, Any] = {}

    async def set_state(self, value: Any) -> None:
        self.value = value

    async def get_state(self) -> str | None:
        return self.value

    async def update_data(self, **kwargs: Any) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict[str, Any]:
        return dict(self.data)

    async def clear(self) -> None:
        self.value = None
        self.data = {}


def _command(args: str | None) -> Any:
    return SimpleNamespace(args=args)


async def _run_command(
    session: AsyncSession, household: Household, owner: User, args: str | None
) -> FakeMessage:
    message = FakeMessage(f"/tagihan {args or ''}")
    await handlers.bills_command(
        message,  # type: ignore[arg-type]
        _command(args),
        session,
        owner,
        household,
    )
    return message


async def test_tagihan_without_bills_shows_how_to_add_one(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = await _run_command(session, household, owner, None)
    assert "/tagihan tambah" in message.answers[0]["text"]
    assert message.answers[0]["reply_to_message_id"] == 700  # threaded in a group


async def test_tagihan_tambah_creates_the_bill_with_a_guessed_category(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = await _run_command(session, household, owner, "tambah listrik 450rb tgl 20")

    assert "ditambahkan" in message.answers[0]["text"]
    bills = await bills_repo.list_bills(session, household.id)
    assert len(bills) == 1
    bill = bills[0]
    assert (bill.name, bill.amount_minor, bill.day_of_month) == ("listrik", 450_000, 20)
    tagihan = await resolve(session, household.id, "tagihan")
    assert bill.category_id == tagihan.id


async def test_tagihan_tambah_rejects_bad_input_and_duplicates(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bad = await _run_command(session, household, owner, "tambah listrik tanpa nominal tgl 20")
    assert "⚠️" in bad.answers[0]["text"]

    await _run_command(session, household, owner, "tambah listrik 450rb tgl 20")
    dup = await _run_command(session, household, owner, "tambah listrik 500rb tgl 21")
    assert "sudah ada" in dup.answers[0]["text"]
    assert len(await bills_repo.list_bills(session, household.id)) == 1


async def test_tagihan_lists_bills_and_whether_this_month_is_paid(
    session: AsyncSession, household: Household, owner: User
) -> None:
    await _run_command(session, household, owner, "tambah listrik 450rb tgl 20")
    listed = await _run_command(session, household, owner, "")
    text = listed.answers[0]["text"]
    assert "listrik" in text and format_amount(450_000) in text
    assert "jatuh tempo" in text

    bill = (await bills_repo.list_bills(session, household.id))[0]
    today = utcnow().astimezone(JAKARTA).date()
    due = service.upcoming_due(bill, today)
    await service.record_payment(session, bill=bill, user=owner, household=household, due=due)

    again = (await _run_command(session, household, owner, "")).answers[0]["text"]
    assert "sudah tercatat" in again


async def test_tagihan_hapus_removes_a_bill_and_reports_unknown_ones(
    session: AsyncSession, household: Household, owner: User
) -> None:
    await _run_command(session, household, owner, "tambah listrik 450rb tgl 20")
    removed = await _run_command(session, household, owner, "hapus LISTRIK")
    assert "dihapus" in removed.answers[0]["text"]
    assert await bills_repo.list_bills(session, household.id) == []

    unknown = await _run_command(session, household, owner, "hapus air")
    assert "tidak ditemukan" in unknown.answers[0]["text"]


async def test_sudah_dibayar_records_the_bill_once_and_strikes_the_buttons(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bill = await _bill(session, household, owner)
    due = date(2026, 12, 20)
    message = FakeMessage("🧾 Listrik jatuh tempo besok")
    callback = FakeCallback(f"bill:pay:{bill.id.hex}:{due.strftime('%Y%m%d')}", message)

    await handlers.bill_pay(callback, session, owner, household)  # type: ignore[arg-type]

    assert "✅" in message.edits[0]["text"] and "450.000" in message.edits[0]["text"]
    txs = list((await session.execute(select(Transaction))).scalars())
    assert len(txs) == 1 and txs[0].recurring_bill_id == bill.id
    assert txs[0].created_by == owner.id

    # A second tap cannot record it twice.
    second = FakeCallback(f"bill:pay:{bill.id.hex}:{due.strftime('%Y%m%d')}", FakeMessage())
    await handlers.bill_pay(second, session, owner, household)  # type: ignore[arg-type]
    assert "sudah tercatat" in second.message.edits[0]["text"]
    assert len(list((await session.execute(select(Transaction))).scalars())) == 1


async def test_nominal_lain_asks_then_records_the_typed_amount(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bill = await _bill(session, household, owner)
    due = date(2026, 12, 20)
    state = FakeState()
    reminder = FakeMessage("🧾 Listrik jatuh tempo besok", message_id=321)
    callback = FakeCallback(f"bill:other:{bill.id.hex}:{due.strftime('%Y%m%d')}", reminder)

    await handlers.bill_other(callback, state, session, owner, household)  # type: ignore[arg-type]

    assert "Berapa nominal" in reminder.answers[0]["text"]
    assert reminder.answers[0]["reply_to_message_id"] == 321
    assert state.value is not None and state.data["bill_id"] == str(bill.id)

    # Not a number: asked again, still waiting.
    bad = FakeMessage("empat ratus")
    await handlers.bill_amount(bad, state, session, owner, household)  # type: ignore[arg-type]
    assert "Nominalnya belum kebaca" in bad.answers[0]["text"]
    assert state.value is not None

    good = FakeMessage("510rb")
    await handlers.bill_amount(good, state, session, owner, household)  # type: ignore[arg-type]
    assert state.value is None
    assert "✅" in good.answers[0]["text"] and "510.000" in good.answers[0]["text"]
    tx = (await session.execute(select(Transaction))).scalars().one()
    assert tx.amount_minor == 510_000 and tx.recurring_bill_id == bill.id
    assert tx.occurred_at.astimezone(JAKARTA).date() == due


async def test_a_button_for_a_deleted_bill_says_so(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from uuid import uuid4

    due = date(2026, 12, 20)
    message = FakeMessage()
    callback = FakeCallback(f"bill:pay:{uuid4().hex}:{due.strftime('%Y%m%d')}", message)
    await handlers.bill_pay(callback, session, owner, household)  # type: ignore[arg-type]
    assert "sudah tidak ada" in message.edits[0]["text"]


def test_due_date_callback_parsing() -> None:
    assert service.due_from_callback("20261220") == date(2026, 12, 20)
    assert service.due_from_callback("garbage") is None


async def test_handler_deps_do_not_leak_between_tests(session: AsyncSession) -> None:
    # Guard: every transaction created above is inside the test transaction (rolled back).
    assert list((await session.execute(select(Transaction))).scalars()) == []
