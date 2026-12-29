"""The shared shopping list: /belanja, prices later, Selesai into one transaction, carry-over."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.handlers import shopping as handler
from finance_bot.services import shopping as service
from hb_core import ShoppingSessionStatus
from hb_db.models import (
    Household,
    ShoppingItem,
    ShoppingSession,
    Transaction,
    TransactionItem,
    User,
)
from hb_db.repositories import shopping as repo

JAKARTA = ZoneInfo("Asia/Jakarta")
GROUP_CHAT = -1009876543


# --------------------------------------------------------------------------- parsing


def test_parse_items_reads_commas_quantities_and_newlines() -> None:
    items = service.parse_items("telur, susu 2, 3 sabun cuci")
    assert [(i.name, i.qty) for i in items] == [("telur", 1), ("susu", 2), ("sabun cuci", 3)]

    assert service.parse_items("roti\n2 kopi") == [
        service.NewItem("roti", 1),
        service.NewItem("kopi", 2),
    ]
    assert service.parse_items("  , ; ") == []


def test_parse_price_plain_and_times() -> None:
    assert service.parse_price("30rb") == service.PriceInput(total_minor=30_000)
    assert service.parse_price("Rp 30.000") == service.PriceInput(total_minor=30_000)
    assert service.parse_price("2x15rb") == service.PriceInput(
        total_minor=30_000, unit_minor=15_000, qty=2
    )
    assert service.parse_price("2 × 15rb").qty == 2
    with pytest.raises(service.ShoppingError):
        service.parse_price("gratis")


def test_parse_price_lines_pairs_names_and_prices() -> None:
    assert service.parse_price_lines("telur 30rb, susu 2x18rb") == [
        ("telur", "30rb"),
        ("susu", "2x18rb"),
    ]
    with pytest.raises(service.ShoppingError):
        service.parse_price_lines("telur")


# --------------------------------------------------------------------------- fakes


class FakeBot:
    def __init__(self) -> None:
        self.edits: list[dict[str, Any]] = []

    async def edit_message_text(self, **kwargs: Any) -> None:
        self.edits.append(kwargs)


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


class FakeMessage:
    _next_id = 900

    def __init__(
        self,
        text: str = "",
        *,
        message_id: int | None = None,
        is_bot: bool = False,
        reply_to: Any | None = None,
    ) -> None:
        self.text = text
        if message_id is None:
            FakeMessage._next_id += 1
            message_id = FakeMessage._next_id
        self.message_id = message_id
        self.chat = SimpleNamespace(id=GROUP_CHAT, type="group")
        self.from_user = SimpleNamespace(
            id=1, is_bot=is_bot, first_name="Ayu", username="ayu", display_name="Ayu"
        )
        self.reply_to_message = reply_to
        self.answers: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []

    async def answer(self, text: str, **kwargs: Any) -> SimpleNamespace:
        self.answers.append({"text": text, **kwargs})
        return SimpleNamespace(message_id=self.message_id + 1000)

    async def edit_text(self, text: str, **kwargs: Any) -> None:
        self.edits.append({"text": text, **kwargs})


class FakeCallback:
    def __init__(self, data: str, message: FakeMessage) -> None:
        self.data = data
        self.message = message
        self.answers: list[str] = []

    async def answer(self, text: str = "", **_: Any) -> None:
        self.answers.append(text)


async def _start(
    session: AsyncSession, household: Household, owner: User, bot: FakeBot, args: str
) -> FakeMessage:
    message = FakeMessage(f"/belanja {args}")
    await handler.belanja(
        message,  # type: ignore[arg-type]
        SimpleNamespace(args=args),  # type: ignore[arg-type]
        session,
        owner,
        household,
        bot,
    )
    return message


async def _items(session: AsyncSession, household: Household) -> list[ShoppingItem]:
    shop = await repo.get_open_session(session, household.id)
    assert shop is not None
    return await repo.items_of(session, shop.id)


def _buttons(message: FakeMessage) -> list[Any]:
    markup = message.answers[0]["reply_markup"]
    return [button for row in markup.inline_keyboard for button in row]


# --------------------------------------------------------------------------- the list


async def test_belanja_creates_a_list_with_buttons(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    message = await _start(session, household, owner, bot, "telur, susu 2")

    reply = message.answers[0]
    assert "Daftar belanja" in reply["text"]
    assert "telur" in reply["text"] and "susu ×2" in reply["text"]
    assert reply["reply_to_message_id"] == message.message_id  # threaded in the group
    labels = [b.text for b in _buttons(message)]
    assert any("Beli telur" in label for label in labels)
    assert "➕ Tambah" in labels and "🧾 Selesai" in labels and "🗑 Batalkan daftar" in labels

    shop = await repo.get_open_session(session, household.id)
    assert shop is not None and shop.message_id == message.message_id + 1000
    assert [i.name for i in await _items(session, household)] == ["telur", "susu"]


async def test_belanja_without_arguments_reposts_the_open_list(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    await _start(session, household, owner, bot, "telur")
    again = await _start(session, household, owner, bot, "")
    assert "Daftar belanja" in again.answers[0]["text"]
    shop = await repo.get_open_session(session, household.id)
    assert shop is not None and shop.message_id == again.message_id + 1000


async def test_belanja_hapus_removes_an_item(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    await _start(session, household, owner, bot, "telur, susu")
    message = await _start(session, household, owner, bot, "hapus susu")

    assert "dihapus" in message.answers[0]["text"]
    assert [i.name for i in await _items(session, household)] == ["telur"]
    assert "1. telur" in bot.edits[-1]["text"] and "2." not in bot.edits[-1]["text"]

    missing = await _start(session, household, owner, bot, "hapus roti")
    assert "tidak ada" in missing.answers[0]["text"]


async def test_without_arguments_and_no_open_list_shows_the_help(
    session: AsyncSession, household: Household, owner: User
) -> None:
    message = await _start(session, household, owner, FakeBot(), "")
    assert "/belanja telur" in message.answers[0]["text"]


# --------------------------------------------------------------------------- prices


async def test_beli_asks_for_the_price_then_records_it(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    await _start(session, household, owner, bot, "telur, susu 2")
    items = await _items(session, household)
    egg = items[0]
    state = FakeState()
    list_message = FakeMessage(message_id=1001, is_bot=True)
    callback = FakeCallback(f"shop:buy:{egg.id.hex}", list_message)

    await handler.shop_callback(callback, state, session, owner, household, bot)  # type: ignore[arg-type]
    question = list_message.answers[0]["text"]
    assert "Harga <b>telur</b>" in question and "30rb" in question and "2x15rb" in question
    assert state.data["item_id"] == str(egg.id)

    answer = FakeMessage("30rb")
    await handler.shopping_price_input(answer, state, session, owner, household, bot)  # type: ignore[arg-type]

    assert state.value is None
    assert "30.000" in answer.answers[0]["text"]
    assert egg.bought is True and egg.total_amount_minor == 30_000
    assert bot.edits and "telur" in bot.edits[-1]["text"] and "30.000" in bot.edits[-1]["text"]


async def test_a_times_price_sets_quantity_and_unit(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    await _start(session, household, owner, bot, "susu")
    milk = (await _items(session, household))[0]
    state = FakeState()
    state.value = "ShoppingPrice:waiting"
    state.data = {"item_id": str(milk.id)}

    await handler.shopping_price_input(FakeMessage("2x15rb"), state, session, owner, household, bot)  # type: ignore[arg-type]

    assert milk.qty == 2 and milk.unit_amount_minor == 15_000 and milk.total_amount_minor == 30_000


async def test_a_price_that_cannot_be_read_keeps_asking(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    await _start(session, household, owner, bot, "telur")
    egg = (await _items(session, household))[0]
    state = FakeState()
    state.value, state.data = "ShoppingPrice:waiting", {"item_id": str(egg.id)}

    message = FakeMessage("gratis")
    await handler.shopping_price_input(message, state, session, owner, household, bot)  # type: ignore[arg-type]
    assert "belum kebaca" in message.answers[0]["text"] and state.value is not None


async def test_replying_to_the_list_with_several_prices_fills_them_all(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    await _start(session, household, owner, bot, "telur, susu")
    shop = await repo.get_open_session(session, household.id)
    assert shop is not None and shop.message_id is not None
    reply_to = FakeMessage(message_id=shop.message_id, is_bot=True)
    message = FakeMessage("telur 30rb, susu 36rb, roti 10rb", reply_to=reply_to)
    message.reply_to_message = reply_to

    filter_ok = await handler.ReplyToListMessage()(message, session=session)  # type: ignore[arg-type]
    assert filter_ok is True

    await handler.price_lines(message, session, owner, household, bot)  # type: ignore[arg-type]

    items = {i.name: i for i in await _items(session, household)}
    assert items["telur"].total_amount_minor == 30_000 and items["telur"].bought
    assert items["susu"].total_amount_minor == 36_000 and items["susu"].bought
    assert "Dicatat" in message.answers[0]["text"] and "roti" in message.answers[0]["text"]


async def test_a_reply_to_another_message_is_not_a_price_reply(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    await _start(session, household, owner, bot, "telur")
    other = FakeMessage(message_id=55555, is_bot=True)
    message = FakeMessage("telur 30rb", reply_to=other)
    assert await handler.ReplyToListMessage()(message, session=session) is False  # type: ignore[arg-type]


# --------------------------------------------------------------------------- finishing


async def test_selesai_with_all_items_priced_records_one_transaction_with_items(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    await _start(session, household, owner, bot, "telur, susu")
    items = {i.name: i for i in await _items(session, household)}
    await service.apply_price(session, items["telur"], service.parse_price("30rb"))
    await service.apply_price(session, items["susu"], service.parse_price("2x18rb"))
    state = FakeState()
    list_message = FakeMessage(message_id=1002, is_bot=True)

    done = FakeCallback("shop:done", list_message)
    await handler.shop_callback(done, state, session, owner, household, bot)  # type: ignore[arg-type]
    assert state.value == "ShoppingStore:waiting"
    assert "Di mana belanjanya" in list_message.edits[0]["text"]
    assert list_message.edits[0]["reply_markup"] is not None

    store_input = FakeMessage("Indomaret")
    await handler.shopping_store_input(store_input, state, session, owner, household, bot)  # type: ignore[arg-type]

    assert state.value is None
    tx = (await session.execute(select(Transaction))).scalars().one()
    assert tx.amount_minor == 30_000 + 36_000
    assert tx.merchant == "Indomaret"
    lines = list((await session.execute(select(TransactionItem))).scalars())
    assert sorted(line.name for line in lines) == ["susu", "telur"]
    closed = (await session.execute(select(ShoppingSession))).scalars().one()
    assert closed.status == ShoppingSessionStatus.CLOSED
    assert closed.transaction_id == tx.id
    assert closed.store == "Indomaret"
    assert any("Belanja selesai" in e["text"] for e in bot.edits) or any(
        "Belanja selesai" in e["text"] for e in list_message.edits
    )
    assert any("Belanja dicatat" in a["text"] for a in store_input.answers)


async def test_selesai_with_unbought_items_asks_first_and_carries_them_over(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    await _start(session, household, owner, bot, "telur, susu")
    items = {i.name: i for i in await _items(session, household)}
    await service.apply_price(session, items["telur"], service.parse_price("30rb"))
    state = FakeState()
    list_message = FakeMessage(message_id=1003, is_bot=True)

    done = FakeCallback("shop:done", list_message)
    await handler.shop_callback(done, state, session, owner, household, bot)  # type: ignore[arg-type]
    question = list_message.edits[0]
    assert "belum dibeli" in question["text"] and "susu" in question["text"]
    labels = [b.text for row in question["reply_markup"].inline_keyboard for b in row]
    assert "Lewati yang belum dibeli" in labels and "⬅️ Isi harganya dulu" in labels

    open_shop = await repo.get_open_session(session, household.id)
    assert open_shop is not None
    skip = FakeCallback(f"shop:skip:{open_shop.id.hex}", list_message)
    await handler.shop_callback(skip, state, session, owner, household, bot)  # type: ignore[arg-type]
    assert state.value == "ShoppingStore:waiting"

    store_skip = FakeCallback("shop:store:skip", list_message)
    await handler.shop_callback(store_skip, state, session, owner, household, bot)  # type: ignore[arg-type]

    tx = (await session.execute(select(Transaction))).scalars().one()
    assert tx.amount_minor == 30_000 and tx.merchant == "Belanja"
    carry_ask = list_message.answers[-1]
    assert "belum dibeli" in carry_ask["text"] and "susu" in carry_ask["text"]
    carry_buttons = [b for row in carry_ask["reply_markup"].inline_keyboard for b in row]
    assert any(b.callback_data == f"shop:carry:{open_shop.id.hex}" for b in carry_buttons)

    carry = FakeCallback(f"shop:carry:{open_shop.id.hex}", list_message)
    await handler.shop_callback(carry, state, session, owner, household, bot)  # type: ignore[arg-type]

    open_shop = await repo.get_open_session(session, household.id)
    assert open_shop is not None and open_shop.status == ShoppingSessionStatus.OPEN
    leftover = await repo.items_of(session, open_shop.id)
    assert [(i.name, i.bought) for i in leftover] == [("susu", False)]


async def test_finishing_without_buying_anything_makes_no_transaction(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    await _start(session, household, owner, bot, "telur")
    shop = await repo.get_open_session(session, household.id)
    assert shop is not None
    state = FakeState()
    list_message = FakeMessage(message_id=1004, is_bot=True)
    await handler.shop_callback(
        FakeCallback(f"shop:skip:{shop.id.hex}", list_message),
        state,
        session,
        owner,
        household,
        bot,
    )  # type: ignore[arg-type]
    await handler.shop_callback(
        FakeCallback("shop:store:skip", list_message), state, session, owner, household, bot
    )  # type: ignore[arg-type]

    assert list((await session.execute(select(Transaction))).scalars()) == []
    assert any("Tidak ada barang yang dibeli" in a["text"] for a in list_message.answers)
    await session.refresh(shop)
    assert shop.status == ShoppingSessionStatus.CLOSED


async def test_cancel_closes_the_list_without_a_transaction(
    session: AsyncSession, household: Household, owner: User
) -> None:
    bot = FakeBot()
    await _start(session, household, owner, bot, "telur")
    state = FakeState()
    list_message = FakeMessage(message_id=1005, is_bot=True)
    await handler.shop_callback(
        FakeCallback("shop:cancel", list_message), state, session, owner, household, FakeBot()
    )  # type: ignore[arg-type]
    assert "dibatalkan" in list_message.edits[0]["text"]
    assert await repo.get_open_session(session, household.id) is None
    assert list((await session.execute(select(Transaction))).scalars()) == []


async def test_a_button_for_a_gone_item_says_so(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from uuid import uuid4

    bot = FakeBot()
    await _start(session, household, owner, bot, "telur")
    list_message = FakeMessage(message_id=1006, is_bot=True)
    await handler.shop_callback(
        FakeCallback(f"shop:del:{uuid4().hex}", list_message),
        FakeState(),
        session,
        owner,
        household,
        bot,
    )  # type: ignore[arg-type]
    assert "sudah tidak ada" in list_message.edits[0]["text"]


def test_render_list_empty_shows_how_to_add() -> None:
    household = SimpleNamespace(name="Rumah Ayu", currency="IDR")
    text = service.render_list(SimpleNamespace(store=None), [], household)  # type: ignore[arg-type]
    assert "Kosong" in text and "/belanja" in text
