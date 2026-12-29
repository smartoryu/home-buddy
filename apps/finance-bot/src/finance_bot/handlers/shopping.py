"""/belanja — a shared shopping list: add items, fill prices later, finish into one transaction."""

from __future__ import annotations

import logging
from html import escape
from typing import Any, cast
from uuid import UUID

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, Filter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.keyboards.shopping import (
    carry_keyboard,
    done_question_keyboard,
    list_keyboard,
    store_keyboard,
)
from finance_bot.replies import reply_kwargs
from finance_bot.services import shopping as shopping_service
from hb_core import ShoppingSessionStatus, format_amount
from hb_db.models import Household, ShoppingItem, ShoppingSession, User
from hb_db.repositories import shopping as shopping_repo

router = Router(name="shopping")
logger = logging.getLogger(__name__)

SHOP_HELP = (
    "<b>🛒 Daftar belanja</b>\n\n"
    "Mulai / tambah: <code>/belanja telur, susu 2, sabun cuci</code>\n"
    "Lihat daftar: <code>/belanja</code>\n"
    "Hapus barang: <code>/belanja hapus susu</code>\n\n"
    "Ketuk <b>Beli</b> untuk mengisi harga (atau balas pesan daftarnya: "
    "<code>telur 30rb, susu 36rb</code>). Ketuk <b>Selesai</b> untuk mencatatnya sebagai satu "
    "transaksi."
)


class ShoppingPrice(StatesGroup):
    waiting = State()  # price for one item (item_id in state data)


class ShoppingAdd(StatesGroup):
    waiting = State()


class ShoppingStore(StatesGroup):
    waiting = State()  # store name after Selesai (optional)


def _uuid(value: str) -> UUID | None:
    try:
        return UUID(hex=value)
    except (ValueError, TypeError):
        return None


async def _open(
    session: AsyncSession, household: Household
) -> tuple[ShoppingSession, list[ShoppingItem]] | None:
    shop = await shopping_repo.get_open_session(session, household.id)
    if shop is None:
        return None
    return shop, await shopping_repo.items_of(session, shop.id)


async def _edit_list(
    bot: Any, session: AsyncSession, shop: ShoppingSession, household: Household, *, note: str = ""
) -> None:
    bot = cast(Any, bot)
    if bot is None or shop.chat_id is None or shop.message_id is None:
        return
    items = await shopping_repo.items_of(session, shop.id)
    try:
        await bot.edit_message_text(
            chat_id=shop.chat_id,
            message_id=shop.message_id,
            text=shopping_service.render_list(shop, items, household, note=note),
            reply_markup=list_keyboard(items),
        )
    except Exception:  # pragma: no cover - the message may be gone or too old
        return


@router.message(Command("belanja", "shopping", "shop"))
async def belanja(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot_instance: Any | None = None,
) -> None:
    reply = reply_kwargs(message)
    if household is None:
        await message.answer("Ketik /start dulu ya.", **reply)
        return
    args = (command.args or "").strip()
    if not args:
        state = await _open(session, household)
        if state is None:
            await message.answer(SHOP_HELP, **reply)
            return
        shop, items = state
        sent = await message.answer(
            shopping_service.render_list(shop, items, household),
            reply_markup=list_keyboard(items),
            **reply,
        )
        await shopping_repo.set_message(
            session, shop, chat_id=message.chat.id, message_id=sent.message_id
        )
        return

    if args.lower().startswith("hapus "):
        name = args[6:].strip()
        state = await _open(session, household)
        if state is None:
            await message.answer("Belum ada daftar belanja yang terbuka.", **reply)
            return
        shop, _items = state
        item = await shopping_repo.find_item_by_name(session, shop.id, name)
        if item is None:
            await message.answer(f"<b>{escape(name)}</b> tidak ada di daftar belanja.", **reply)
            return
        await shopping_repo.remove_item(session, item)
        await _edit_list(bot_instance, session, shop, household)
        await message.answer(f"🗑️ <b>{escape(name)}</b> dihapus dari daftar.", **reply)
        return

    try:
        shop, _added = await shopping_service.add_from_text(
            session, household=household, user=user, text=args, chat_id=message.chat.id
        )
    except shopping_service.ShoppingError as exc:
        await message.answer(f"⚠️ {exc}", **reply)
        return
    items = await shopping_repo.items_of(session, shop.id)
    sent = await message.answer(
        shopping_service.render_list(shop, items, household),
        reply_markup=list_keyboard(items),
        **reply,
    )
    await shopping_repo.set_message(
        session, shop, chat_id=message.chat.id, message_id=sent.message_id
    )


class ReplyToListMessage(Filter):
    """A reply to the bot's open shopping-list message (used for "telur 30rb, susu 36rb")."""

    async def __call__(self, message: Message, session: AsyncSession | None = None) -> bool:
        reply = message.reply_to_message
        if reply is None or session is None or message.chat is None:
            return False
        shop = await shopping_repo.open_session_by_message(
            session, chat_id=message.chat.id, message_id=reply.message_id
        )
        return shop is not None


@router.message(ReplyToListMessage(), F.text & ~F.text.startswith("/"))
async def price_lines(
    message: Message,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot_instance: Any | None = None,
) -> None:
    reply = reply_kwargs(message)
    if user is None or household is None or message.reply_to_message is None:
        return
    state = await _open(session, household)
    if state is None:
        return
    shop, _items = state
    try:
        pairs = shopping_service.parse_price_lines(message.text or "")
    except shopping_service.ShoppingError as exc:
        await message.answer(f"⚠️ {exc}", **reply)
        return
    done: list[str] = []
    missing: list[str] = []
    invalid: list[str] = []
    for name, price_text in pairs:
        item = await shopping_repo.find_item_by_name(session, shop.id, name)
        if item is None:
            missing.append(name)
            continue
        try:
            price = shopping_service.parse_price(price_text, currency=household.currency)
        except shopping_service.ShoppingError:
            invalid.append(name)
            continue
        await shopping_service.apply_price(session, item, price)
        done.append(f"{item.name} {format_amount(price.total_minor, household.currency)}")
    await _edit_list(bot_instance, session, shop, household)
    lines = []
    if done:
        lines.append("✅ Dicatat: " + ", ".join(done))
    if missing:
        lines.append("Tidak ada di daftar: " + ", ".join(escape(n) for n in missing))
    if invalid:
        lines.append("Harga tidak kebaca: " + ", ".join(escape(n) for n in invalid))
    if not lines:
        return
    await message.answer("\n".join(lines), **reply)


@router.callback_query(F.data.startswith("shop:"))
async def shop_callback(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot_instance: Any | None = None,
) -> None:
    data = callback.data or ""
    message = cast(Any, callback.message)
    await callback.answer()

    if data == "shop:nocarry":
        if message is not None and hasattr(message, "edit_text"):
            await message.edit_text("Oke, barang yang belum dibeli tidak dipindahkan.")
        return

    if user is None or household is None or message is None:
        return

    if data == "shop:add":
        await state.set_state(ShoppingAdd.waiting)
        await message.answer(
            "➕ Tulis barang yang mau ditambah (pisahkan dengan koma): "
            "<code>roti, 2 telur</code>.\nKetik /cancel untuk batal.",
            **reply_kwargs(message),
        )
        return

    if data == "shop:refresh":
        active = await _open(session, household)
        if active is None:
            await message.edit_text("Tidak ada daftar belanja yang terbuka.")
            return
        shop, items = active
        await message.edit_text(
            shopping_service.render_list(shop, items, household),
            reply_markup=list_keyboard(items),
        )
        return

    if data == "shop:done":
        active = await _open(session, household)
        if active is None:
            await message.edit_text("Tidak ada daftar belanja yang terbuka.")
            return
        shop, items = active
        unbought = shopping_service.unbought_items(items)
        if unbought:
            names = ", ".join(item.name for item in unbought)
            await message.edit_text(
                f"🛒 Masih ada <b>{len(unbought)}</b> barang yang belum dibeli: "
                f"{escape(names)}.\n\n"
                "Mau lewati yang belum dibeli, atau isi harganya dulu?",
                reply_markup=done_question_keyboard(shop.id.hex),
            )
            return
        await _ask_store(message, state, shop)
        return

    if data.startswith("shop:skip:"):
        shop_id = _uuid(data.split(":", 2)[2])
        shop = await shopping_repo.get_session(session, shop_id) if shop_id else None
        if shop is None or shop.household_id != household.id:
            await message.edit_text("Daftar belanja ini sudah tidak ada.")
            return
        await _ask_store(message, state, shop)
        return

    if data == "shop:store:skip":
        await _finish(
            message, state, session, user, household, store=None, bot_instance=bot_instance
        )
        return

    if data.startswith("shop:carry:"):
        shop_id = _uuid(data.split(":", 2)[2])
        source = await shopping_repo.get_session(session, shop_id) if shop_id else None
        if source is None or source.household_id != household.id:
            await message.edit_text("Daftar belanja ini sudah tidak ada.")
            return
        items = await shopping_repo.items_of(session, source.id)
        leftover = shopping_service.unbought_items(items)
        if not leftover:
            await message.edit_text("Semua barang sudah dibeli.")
            return
        new_shop = await shopping_service.carry_over(
            session,
            household=household,
            user=user,
            items=items,
            chat_id=message.chat.id if hasattr(message, "chat") else None,
        )
        await message.edit_text(
            f"📋 {len(leftover)} barang dipindahkan ke daftar belanja berikutnya."
        )
        new_items = await shopping_repo.items_of(session, new_shop.id)
        sent = await message.answer(
            shopping_service.render_list(new_shop, new_items, household),
            reply_markup=list_keyboard(new_items),
            **reply_kwargs(message),
        )
        await shopping_repo.set_message(
            session, new_shop, chat_id=message.chat.id, message_id=sent.message_id
        )
        return

    if data == "shop:cancel":
        active = await _open(session, household)
        if active is None:
            await message.edit_text("Tidak ada daftar belanja yang terbuka.")
            return
        shop, _items = active
        await shopping_repo.close_session(session, shop, status=ShoppingSessionStatus.CANCELLED)
        await message.edit_text("🗑 Daftar belanja dibatalkan.")
        return

    if data.startswith("shop:buy:") or data.startswith("shop:del:"):
        action, item_id_raw = data.split(":", 2)[1], data.split(":", 2)[2]
        item_id = _uuid(item_id_raw)
        item = await shopping_repo.get_item(session, item_id) if item_id else None
        session_row = await shopping_repo.get_session(session, item.session_id) if item else None
        if (
            item is None
            or item.removed_at is not None
            or session_row is None
            or session_row.household_id != household.id
        ):
            await message.edit_text("Barang ini sudah tidak ada di daftar.")
            return
        shop = session_row
        if action == "del":
            await shopping_repo.remove_item(session, item)
            await _edit_list(bot_instance, session, shop, household)
            return
        await state.set_state(ShoppingPrice.waiting)
        await state.update_data(item_id=str(item.id))
        qty = int(item.qty) if item.qty == int(item.qty) else item.qty
        qty_text = f" ×{qty}" if qty != 1 else ""
        await message.answer(
            f"Harga <b>{escape(item.name)}</b>{qty_text}? Contoh: <code>30rb</code> atau "
            "<code>2x15rb</code>.\nKetik /cancel untuk batal.",
            **reply_kwargs(message),
        )


async def _ask_store(message: Any, state: FSMContext, shop: ShoppingSession) -> None:
    await state.set_state(ShoppingStore.waiting)
    await state.update_data(session_id=str(shop.id))
    await message.edit_text(
        "🧾 Di mana belanjanya? Tulis nama tokonya, atau ketuk <b>Lewati</b>.\n"
        "(Ketik /cancel untuk membatalkan.)",
        reply_markup=store_keyboard(),
    )


async def _finish(
    message: Any,
    state: FSMContext,
    session: AsyncSession,
    user: User,
    household: Household,
    *,
    store: str | None,
    bot_instance: Any | None = None,
) -> None:
    data = await state.get_data() if state is not None else {}
    shop_id = _uuid(str(data.get("session_id") or ""))
    shop = await shopping_repo.get_session(session, shop_id) if shop_id else None
    if shop is None or shop.household_id != household.id:
        active = await _open(session, household)
        if active is None:
            if message is not None and hasattr(message, "edit_text"):
                await message.edit_text("Tidak ada daftar belanja yang terbuka.")
            return
        shop = active[0]
    if state is not None:
        await state.clear()
    items = await shopping_repo.items_of(session, shop.id)
    view = await shopping_service.close_into_transaction(
        session, household=household, user=user, shop=shop, items=items, store=store
    )
    receipt = shopping_service.receipt_text(shop, items, household)

    edited = False
    if bot_instance is not None and shop.chat_id is not None and shop.message_id is not None:
        try:
            await cast(Any, bot_instance).edit_message_text(
                chat_id=shop.chat_id, message_id=shop.message_id, text=receipt
            )
            edited = True
        except Exception:  # pragma: no cover - the list message may be gone
            logger.warning("could not edit the finished shopping list", exc_info=True)
    sender = getattr(getattr(message, "from_user", None), "is_bot", False)
    if not edited and message is not None and hasattr(message, "edit_text") and sender:
        # A callback's message is the bot's own list message, so it can be edited in place.
        try:
            await message.edit_text(receipt)
        except Exception:  # pragma: no cover
            logger.warning("could not edit the finished shopping list", exc_info=True)

    unbought = shopping_service.unbought_items(items)
    if view is None:
        await message.answer(
            "Daftar ditutup. Tidak ada barang yang dibeli, jadi tidak ada transaksi."
        )
    else:
        await message.answer(
            f"✅ Belanja dicatat: <b>{format_amount(view.amount_minor, view.currency)}</b> "
            f"· {len(view.items)} barang.\n"
            "Salah? Balas pesan catatannya, atau ubah lewat /riwayat."
        )
    if unbought:
        names = ", ".join(item.name for item in unbought)
        await message.answer(
            f"🛒 <b>{len(unbought)}</b> barang belum dibeli: {escape(names)}.\n"
            "Pindahkan ke daftar berikutnya?",
            reply_markup=carry_keyboard(shop.id.hex),
        )


@router.message(ShoppingPrice.waiting, F.text & ~F.text.startswith("/"))
async def shopping_price_input(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot_instance: Any | None = None,
) -> None:
    reply = reply_kwargs(message)
    if user is None or household is None:
        await state.clear()
        return
    data = await state.get_data()
    item_id = _uuid(str(data.get("item_id") or ""))
    item = await shopping_repo.get_item(session, item_id) if item_id else None
    shop = await shopping_repo.get_session(session, item.session_id) if item else None
    if (
        item is None
        or item.removed_at is not None
        or shop is None
        or shop.household_id != household.id
    ):
        await state.clear()
        await message.answer("Barangnya sudah tidak ada di daftar.", **reply)
        return
    try:
        price = shopping_service.parse_price(message.text or "", currency=household.currency)
    except shopping_service.ShoppingError as exc:
        await message.answer(f"⚠️ {exc}", **reply)
        return
    await state.clear()
    await shopping_service.apply_price(session, item, price)
    await _edit_list(bot_instance, session, shop, household)
    await message.answer(
        f"✅ <b>{escape(item.name)}</b> · {format_amount(price.total_minor, household.currency)}",
        **reply,
    )


@router.message(ShoppingAdd.waiting, F.text & ~F.text.startswith("/"))
async def shopping_add_input(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot_instance: Any | None = None,
) -> None:
    reply = reply_kwargs(message)
    if user is None or household is None:
        await state.clear()
        return
    try:
        shop, added = await shopping_service.add_from_text(
            session,
            household=household,
            user=user,
            text=message.text or "",
            chat_id=message.chat.id,
        )
    except shopping_service.ShoppingError as exc:
        await message.answer(f"⚠️ {exc}", **reply)
        return
    await state.clear()
    await _edit_list(bot_instance, session, shop, household)
    names = ", ".join(item.name for item in added)
    await message.answer(f"➕ Ditambahkan: {escape(names)}", **reply)


@router.message(ShoppingStore.waiting, F.text & ~F.text.startswith("/"))
async def shopping_store_input(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot_instance: Any | None = None,
) -> None:
    if user is None or household is None:
        await state.clear()
        return
    await _finish(
        message,
        state,
        session,
        user,
        household,
        store=(message.text or "").strip() or None,
        bot_instance=bot_instance,
    )
