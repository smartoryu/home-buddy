"""Inline keyboards for recurring-bill reminders."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def reminder_keyboard(bill_id: UUID, due: date) -> InlineKeyboardMarkup:
    suffix = f"{bill_id.hex}:{due.strftime('%Y%m%d')}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Sudah dibayar", callback_data=f"bill:pay:{suffix}"),
                InlineKeyboardButton(text="✏️ Nominal lain", callback_data=f"bill:other:{suffix}"),
            ]
        ]
    )
