"""The Ubah menu of a saved entry: note and account buttons, and picking an account."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from aiogram.types import Chat, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.handlers import editing as handler
from finance_bot.keyboards.edit import transaction_accounts, transaction_edit_menu
from hb_core import TransactionSource
from hb_db.models import Household, Transaction, User
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.categories import resolve
from hb_db.repositories.households import create_account, default_account

JAKARTA = ZoneInfo("Asia/Jakarta")


def test_the_menu_offers_note_and_account_and_stays_under_the_callback_limit() -> None:
    markup = transaction_edit_menu("a" * 32)
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert data == [
        f"t:field:{'a' * 32}:amount",
        f"t:field:{'a' * 32}:date",
        f"t:field:{'a' * 32}:merchant",
        f"t:field:{'a' * 32}:note",
        f"t:cats:{'a' * 32}",
        f"t:accs:{'a' * 32}",
    ]
    assert all(len(item.encode()) <= 64 for item in data)


def test_account_buttons_tick_the_current_one() -> None:
    markup = transaction_accounts(
        "t" * 32, [("1" * 32, "Tunai"), ("2" * 32, "BCA")], current="2" * 32
    )
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert labels == ["Tunai", "✅ BCA"]
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert data[1] == f"t:acc:{'t' * 32}:22222222"
    assert all(len(item.encode()) <= 64 for item in data)


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **_: Any) -> None:
        self.sent.append((chat_id, text))


class FakeCallback:
    def __init__(self, data: str, message: Message) -> None:
        self.data = data
        self.message = message
        self.edits: list[str] = []
        self.markups: list[Any] = []

    async def answer(self, *_: Any, **__: Any) -> None:
        return None


async def _transaction(session: AsyncSession, household: Household, owner: User) -> Transaction:
    account = await default_account(session, owner)
    category = await resolve(session, household.id, "makan")
    return await transactions_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=owner.id,
        account_id=account.id,
        category_id=category.id,
        amount_minor=45_000,
        currency="IDR",
        occurred_at=datetime(2026, 10, 12, 19, 30, tzinfo=JAKARTA),
        merchant="Sate",
        source=TransactionSource.TEXT,
    )


def _message(captured: dict[str, Any]) -> Message:
    message = Message(
        message_id=1, date=datetime(2026, 10, 12, tzinfo=JAKARTA), chat=Chat(id=1, type="private")
    )

    async def edit_text(text: str, **_: Any) -> None:
        captured["text"] = text

    async def edit_reply_markup(reply_markup: Any = None, **_: Any) -> None:
        captured["markup"] = reply_markup

    object.__setattr__(message, "edit_text", edit_text)
    object.__setattr__(message, "edit_reply_markup", edit_reply_markup)
    return message


async def test_account_menu_lists_same_currency_accounts_and_picking_one_moves_the_entry(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bca = await create_account(session, household_id=household.id, name="BCA", kind="bank")
    await create_account(
        session, household_id=household.id, name="Dollar", kind="bank", currency="USD"
    )
    tx = await _transaction(session, household, owner)

    shown: dict[str, Any] = {}
    await handler.transaction_accounts_menu(
        FakeCallback(f"t:accs:{tx.id.hex}", _message(shown)),  # type: ignore[arg-type]
        session,
        household,
    )
    labels = [b.text for row in shown["markup"].inline_keyboard for b in row]
    assert "BCA" in labels and "Dollar" not in labels  # a USD account cannot hold an IDR entry
    assert any(label.startswith("✅") for label in labels)  # the current account is ticked

    done: dict[str, Any] = {}
    bot = FakeBot()
    await handler.transaction_set_account(
        FakeCallback(f"t:acc:{tx.id.hex}:{bca.id.hex[:8]}", _message(done)),  # type: ignore[arg-type]
        session,
        owner,
        household,
        bot,  # type: ignore[arg-type]
    )
    assert tx.account_id == bca.id
    assert "akun" in done["text"] and "BCA" in done["text"]

    # an unknown or stale button changes nothing
    gone: dict[str, Any] = {}
    await handler.transaction_set_account(
        FakeCallback(f"t:acc:{tx.id.hex}:deadbeef", _message(gone)),  # type: ignore[arg-type]
        session,
        owner,
        household,
        bot,  # type: ignore[arg-type]
    )
    assert tx.account_id == bca.id and "sudah tidak ada" in gone["text"]


async def test_riwayat_groups_by_day_then_category_and_lists_amount_and_note(
    session: AsyncSession, household: Household, owner: User
) -> None:
    account = await default_account(session, owner)

    async def add(
        day: int, hour: int, slug: str, amount: int, note: str | None, merchant: str | None
    ):
        category = await resolve(session, household.id, slug)
        tx = await transactions_repo.create_transaction(
            session,
            household_id=household.id,
            created_by=owner.id,
            account_id=account.id,
            category_id=category.id,
            amount_minor=amount,
            currency="IDR",
            occurred_at=datetime(2026, 10, day, hour, 0, tzinfo=JAKARTA),
            merchant=merchant,
            source=TransactionSource.TEXT,
        )
        tx.note = note
        return tx

    await add(12, 9, "makan", 20_000, "sarapan <bubur>", "Bubur")
    await add(12, 19, "makan", 45_000, "x" * 120, None)
    await add(12, 12, "transport", 30_000, None, "Gojek")  # no note: the store stands in
    await add(11, 8, "makan", 15_000, None, None)  # neither: just the amount
    await session.flush()

    answers: list[dict[str, Any]] = []

    class Msg:
        async def answer(self, text: str, **kwargs: Any) -> None:
            answers.append({"text": text, **kwargs})

    await handler.history(Msg(), session, household)  # type: ignore[arg-type]
    text = answers[0]["text"]
    lines = text.split("\n")

    # newest day first, each day once, each category once per day
    assert lines.index("<b>12 Okt 2026</b>") < lines.index("<b>11 Okt 2026</b>")
    assert text.count("<b>12 Okt 2026</b>") == 1
    day12 = text[text.index("<b>12 Okt 2026</b>") : text.index("<b>11 Okt 2026</b>")]
    assert day12.count("Makan &amp; Minum") == 1 and day12.count("Transport") == 1
    assert day12.index("Makan") < day12.index("Transport")  # the 19:00 meal is the day's newest

    # items are amount + note, newest first; no member name, no category repeated per line
    assert "  • Rp 45.000 · " + "x" * 79 + "…" in day12
    assert day12.index("Rp 45.000") < day12.index("Rp 20.000")
    assert "  • Rp 20.000 · sarapan &lt;bubur&gt;" in day12  # note wins over the store, escaped
    assert "  • Rp 30.000 · Gojek" in day12  # store only when there is no note
    assert "  • Rp 15.000" in text and "Rp 15.000 ·" not in text  # neither note nor store
    assert "Ayu" not in text and "📝" not in text

    # one button per entry, in the order they appear in the text
    labels = [row[0].text for row in answers[0]["reply_markup"].inline_keyboard]
    assert len(labels) == 4
    assert [label.split(" ")[2] for label in labels] == ["45.000", "20.000", "30.000", "15.000"]
