"""Draft keyboard.

``callback_data`` has a hard 64-byte limit, so ids travel as 32-char hex and accounts as their
index in the household's stable account list — never as two UUIDs in one payload.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from hb_core import EXPENSE_CATEGORIES, INCOME_CATEGORIES
from hb_db.models import Account, Draft
from hb_db.repositories.views import CSV_COLUMNS  # noqa: F401  (documents the sibling contract)


def draft_keyboard(
    draft: Draft,
    *,
    accounts: list[Account],
    needs_review: bool,
    currency: str = "IDR",
) -> InlineKeyboardMarkup:
    hex_id = draft.id.hex
    rows: list[list[InlineKeyboardButton]] = []

    if not needs_review:
        rows.append([InlineKeyboardButton(text="✅ Simpan", callback_data=f"d:save:{hex_id}")])

    rows.append(
        [
            InlineKeyboardButton(text="✏️ Ubah", callback_data=f"d:edit:{hex_id}"),
            InlineKeyboardButton(text="🏷️ Kategori", callback_data=f"d:cats:{hex_id}"),
        ]
    )
    if len(accounts) > 1:
        rows.append([InlineKeyboardButton(text="💳 Akun", callback_data=f"d:accts:{hex_id}")])
    rows.append([InlineKeyboardButton(text="🗑️ Buang", callback_data=f"d:drop:{hex_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def batch_keyboard(batch_hex: str) -> InlineKeyboardMarkup:
    """One decision for a whole date-led message: keep it all, or throw it all away."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Simpan semua", callback_data=f"d:saveall:{batch_hex}")],
            [InlineKeyboardButton(text="🗑️ Buang", callback_data=f"d:dropall:{batch_hex}")],
        ]
    )


def category_keyboard(draft: Draft, *, kind: str = "expense") -> InlineKeyboardMarkup:
    hex_id = draft.id.hex
    categories = INCOME_CATEGORIES if kind == "income" else EXPENSE_CATEGORIES
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []

    for category in categories:
        callback = f"d:cat:{hex_id}:{category.slug}"
        if len(callback.encode()) > 64:  # pragma: no cover - slugs are short by construction
            continue
        row.append(InlineKeyboardButton(text=category.label, callback_data=callback))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)

    rows.append([InlineKeyboardButton(text="↩️ Kembali", callback_data=f"d:back:{hex_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def account_keyboard(draft: Draft, accounts: list[Account]) -> InlineKeyboardMarkup:
    hex_id = draft.id.hex
    rows = [
        [InlineKeyboardButton(text=account.name, callback_data=f"d:acct:{hex_id}:{index}")]
        for index, account in enumerate(accounts)
    ]
    rows.append([InlineKeyboardButton(text="↩️ Kembali", callback_data=f"d:back:{hex_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def parse_draft_id(raw: str) -> str:
    """Validate the hex id from callback data before it reaches ``UUID(hex=…)``."""
    if len(raw) != 32 or any(ch not in "0123456789abcdef" for ch in raw):
        raise ValueError("not a draft id")
    return raw
