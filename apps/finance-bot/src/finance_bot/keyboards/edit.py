"""Keyboards for editing a draft or an existing transaction."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from hb_core import EXPENSE_CATEGORIES, INCOME_CATEGORIES

DRAFT_FIELDS = ("amount", "date", "merchant")
#: A saved entry can also change its note and account.
TRANSACTION_FIELDS = ("amount", "date", "merchant", "note")
FIELD_LABELS = {
    "amount": "💰 Nominal",
    "date": "📅 Tanggal",
    "merchant": "🏪 Toko",
    "note": "📝 Catatan",
}


def draft_edit_menu(draft_hex: str) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=FIELD_LABELS[field], callback_data=f"d:field:{draft_hex}:{field}"
            )
        ]
        for field in DRAFT_FIELDS
    ]
    rows.append([InlineKeyboardButton(text="🏷️ Kategori", callback_data=f"d:cats:{draft_hex}")])
    rows.append([InlineKeyboardButton(text="↩️ Kembali", callback_data=f"d:back:{draft_hex}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def transaction_edit_menu(hex_id: str) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=FIELD_LABELS[field], callback_data=f"t:field:{hex_id}:{field}")]
        for field in TRANSACTION_FIELDS
    ]
    rows.append([InlineKeyboardButton(text="🏷️ Kategori", callback_data=f"t:cats:{hex_id}")])
    rows.append([InlineKeyboardButton(text="👛 Akun", callback_data=f"t:accs:{hex_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def transaction_accounts(
    hex_id: str, accounts: list[tuple[str, str]], *, current: str | None = None
) -> InlineKeyboardMarkup:
    """One button per account (``(account hex, name)``); the current one is ticked.

    Telegram caps callback_data at 64 bytes, so only the first 8 hex characters of the account id
    travel in the button (``t:acc:`` + 32 + ``:`` + 8 = 47); the handler matches them inside the
    household.
    """
    buttons = [
        InlineKeyboardButton(
            text=("✅ " if account_hex == current else "") + name[:40],
            callback_data=f"t:acc:{hex_id}:{account_hex[:8]}",
        )
        for account_hex, name in accounts
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def transaction_categories(hex_id: str, *, kind: str = "expense") -> InlineKeyboardMarkup:
    categories = INCOME_CATEGORIES if kind == "income" else EXPENSE_CATEGORIES
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for category in categories:
        row.append(
            InlineKeyboardButton(
                text=category.label, callback_data=f"t:cat:{hex_id}:{category.slug}"
            )
        )
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def history_item(hex_id: str, label: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=label[:60], callback_data=f"t:edit:{hex_id}")
