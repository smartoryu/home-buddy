"""Buttons under a report: one per category with spend, and a way back to the overview."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from hb_core import MonthPeriod
from hb_db.repositories.views import CategoryTotal

#: callback_data is limited to 64 bytes: "rep:c:<slug>:<YYYYMM>" stays far below it.
PREFIX = "rep"


def category_keyboard(categories: list[CategoryTotal], period: MonthPeriod) -> InlineKeyboardMarkup:
    """Two buttons per row, biggest category first (the order of the report)."""
    stamp = f"{period.year:04d}{period.month:02d}"
    buttons = [
        InlineKeyboardButton(
            text=category.label, callback_data=f"{PREFIX}:c:{category.slug}:{stamp}"
        )
        for category in categories
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_keyboard(period: MonthPeriod) -> InlineKeyboardMarkup:
    stamp = f"{period.year:04d}{period.month:02d}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⬅️ Ringkasan bulan ini", callback_data=f"{PREFIX}:o:{stamp}"
                )
            ]
        ]
    )


def parse_callback(data: str | None) -> tuple[str, str | None, MonthPeriod] | None:
    """``rep:c:makan:202612`` → ("c", "makan", 2026-12); ``rep:o:202612`` → ("o", None, 2026-12)."""
    parts = (data or "").split(":")
    if len(parts) < 3 or parts[0] != PREFIX or parts[1] not in {"c", "o"}:
        return None
    stamp = parts[-1]
    if len(stamp) != 6 or not stamp.isdigit():
        return None
    try:
        period = MonthPeriod(int(stamp[:4]), int(stamp[4:]))
    except ValueError:
        return None
    slug = parts[2] if parts[1] == "c" and len(parts) == 4 else None
    if parts[1] == "c" and not slug:
        return None
    return parts[1], slug, period
