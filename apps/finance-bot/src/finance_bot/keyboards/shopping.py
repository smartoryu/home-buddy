"""Inline keyboards for the shared shopping list."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from hb_db.models import ShoppingItem


def list_keyboard(items: list[ShoppingItem]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for item in items:
        if item.removed_at is not None:
            continue
        short = item.name[:24]
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"✅ Beli {short}", callback_data=f"shop:buy:{item.id.hex}"
                ),
                InlineKeyboardButton(text="✖", callback_data=f"shop:del:{item.id.hex}"),
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(text="➕ Tambah", callback_data="shop:add"),
            InlineKeyboardButton(text="🧾 Selesai", callback_data="shop:done"),
        ]
    )
    rows.append([InlineKeyboardButton(text="🗑 Batalkan daftar", callback_data="shop:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def done_question_keyboard(session_hex: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Lewati yang belum dibeli", callback_data=f"shop:skip:{session_hex}"
                )
            ],
            [InlineKeyboardButton(text="⬅️ Isi harganya dulu", callback_data="shop:refresh")],
        ]
    )


def store_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Lewati", callback_data="shop:store:skip")]]
    )


def carry_keyboard(session_hex: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📋 Pindahkan ke daftar berikutnya",
                    callback_data=f"shop:carry:{session_hex}",
                )
            ],
            [InlineKeyboardButton(text="Tidak", callback_data="shop:nocarry")],
        ]
    )
