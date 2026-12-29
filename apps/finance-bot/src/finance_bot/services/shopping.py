"""Shopping list: parsing items and prices, rendering the list, and closing it into one expense.

A shopping session is one trip's list. Items can be added, removed and priced at any time; when
the list is finished the bought items become ONE transaction whose lines are the items, in the
Belanja category (guessed, and editable afterwards like any transaction).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from html import escape

from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import (
    AmountParseError,
    ExtractedItem,
    ShoppingSessionStatus,
    TransactionSource,
    format_amount,
    guess_category,
    parse_amount,
    utcnow,
)
from hb_db.models import Household, ShoppingItem, ShoppingSession, User
from hb_db.repositories import shopping as shopping_repo
from hb_db.repositories import transactions as tx_repo
from hb_db.repositories.categories import resolve
from hb_db.repositories.households import default_account
from hb_db.repositories.views import TransactionView


class ShoppingError(Exception):
    """A shopping-list problem the user can fix, with a message meant for them."""


@dataclass(frozen=True, slots=True)
class NewItem:
    name: str
    qty: int = 1


@dataclass(frozen=True, slots=True)
class PriceInput:
    total_minor: int
    unit_minor: int | None = None
    qty: int | None = None


_QTY_PREFIX = re.compile(r"^(\d{1,3})\s+(.+)$")
_QTY_SUFFIX = re.compile(r"^(.+?)\s+(\d{1,3})$")
_TIMES = re.compile(r"^(\d{1,3})\s*[x×]\s*(.+)$", re.IGNORECASE)


def parse_items(text: str) -> list[NewItem]:
    """``telur, susu 2, 3 sabun cuci`` → items with an optional quantity in front or behind."""
    items: list[NewItem] = []
    for chunk in re.split(r"[,;\n]+", text):
        chunk = chunk.strip()
        if not chunk:
            continue
        qty = 1
        name = chunk
        match = _QTY_PREFIX.match(chunk)
        if match is not None:
            qty, name = int(match.group(1)), match.group(2)
        else:
            match = _QTY_SUFFIX.match(chunk)
            if match is not None:
                name, qty = match.group(1), int(match.group(2))
        name = " ".join(name.split())[:120]
        if not name or not 1 <= qty <= 999:
            continue
        items.append(NewItem(name=name, qty=qty))
    return items


def parse_price(text: str, *, currency: str = "IDR") -> PriceInput:
    """``30rb`` (total for the line) or ``2x15rb`` (quantity × unit price)."""
    raw = " ".join(text.split())
    try:
        match = _TIMES.match(raw)
        if match is not None:
            qty = int(match.group(1))
            unit = parse_amount(match.group(2), currency=currency)
            if qty < 1 or unit <= 0:
                raise ShoppingError("Harga dan jumlahnya harus lebih dari nol.")
            return PriceInput(total_minor=qty * unit, unit_minor=unit, qty=qty)
        total = parse_amount(raw, currency=currency)
    except AmountParseError as exc:
        raise ShoppingError(
            "Harganya belum kebaca. Contoh: <code>30rb</code> atau <code>2x15rb</code>."
        ) from exc
    if total <= 0:
        raise ShoppingError("Harganya harus lebih dari nol.")
    return PriceInput(total_minor=total)


def parse_price_lines(text: str) -> list[tuple[str, str]]:
    """``telur 30rb, susu 2x18rb`` → ``[("telur", "30rb"), ("susu", "2x18rb")]``."""
    pairs: list[tuple[str, str]] = []
    for chunk in re.split(r"[,;\n]+", text):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.rsplit(None, 1)
        if len(parts) != 2:
            raise ShoppingError(
                "Tulis nama barang lalu harganya, contoh: <code>telur 30rb, susu 36rb</code>"
            )
        pairs.append((parts[0].strip(), parts[1].strip()))
    if not pairs:
        raise ShoppingError("Tulis nama barang lalu harganya, contoh: <code>telur 30rb</code>")
    return pairs


def active_items(items: list[ShoppingItem]) -> list[ShoppingItem]:
    return [item for item in items if item.removed_at is None]


def unbought_items(items: list[ShoppingItem]) -> list[ShoppingItem]:
    return [item for item in active_items(items) if not item.bought]


def render_list(
    shop: ShoppingSession, items: list[ShoppingItem], household: Household, *, note: str = ""
) -> str:
    active = active_items(items)
    bought = [item for item in active if item.bought]
    total = sum(int(item.total_amount_minor or 0) for item in bought)
    lines = ["🛒 <b>Daftar belanja</b>", f"<i>{escape(household.name)}</i>", ""]
    if not active:
        lines.append("Kosong. Tambah barang dengan <code>/belanja telur, susu</code>")
    for index, item in enumerate(active, start=1):
        mark = "✅" if item.bought else "☐"
        qty = int(item.qty) if item.qty == int(item.qty) else item.qty
        qty_text = f" ×{qty}" if qty != 1 else ""
        price = ""
        if item.bought and item.total_amount_minor is not None:
            price = f" · {format_amount(item.total_amount_minor, household.currency)}"
        lines.append(f"{mark} {index}. {escape(item.name)}{qty_text}{price}")
    lines += [
        "",
        f"Total dibeli: <b>{format_amount(total, household.currency)}</b>",
    ]
    if note:
        lines += ["", f"ℹ️ {note}"]
    lines += [
        "",
        "<i>Ketuk Beli untuk mengisi harga, atau balas pesan ini: "
        "<code>telur 30rb, susu 36rb</code></i>",
    ]
    return "\n".join(lines)


async def add_from_text(
    session: AsyncSession,
    *,
    household: Household,
    user: User | None,
    text: str,
    chat_id: int,
) -> tuple[ShoppingSession, list[ShoppingItem]]:
    """Add the parsed items to the open list (creating one if needed). Returns the added rows."""
    parsed = parse_items(text)
    if not parsed:
        raise ShoppingError(
            "Barangnya belum ada. Contoh: <code>/belanja telur, susu 2, sabun cuci</code>"
        )
    shop = await shopping_repo.open_session(
        session,
        household_id=household.id,
        opened_by=user.id if user is not None else None,
        chat_id=chat_id,
    )
    added = []
    for new in parsed:
        added.append(
            await shopping_repo.add_item(
                session,
                session_id=shop.id,
                name=new.name,
                qty=Decimal(new.qty),
                added_by=user.id if user is not None else None,
            )
        )
    return shop, added


async def apply_price(session: AsyncSession, item: ShoppingItem, price: PriceInput) -> ShoppingItem:
    """Set the price on one item. ``2x15rb`` sets qty, unit and total; ``30rb`` the line total."""
    qty = Decimal(price.qty) if price.qty is not None else Decimal(item.qty)
    unit: int | None
    if price.unit_minor is not None:
        unit = price.unit_minor
    else:
        whole = int(qty) if qty == int(qty) else 0
        unit = price.total_minor // whole if whole > 0 and price.total_minor % whole == 0 else None
    item.qty = qty
    item.unit_amount_minor = unit
    item.total_amount_minor = price.total_minor
    item.bought = True
    session.add(item)
    await session.flush()
    return item


async def close_into_transaction(
    session: AsyncSession,
    *,
    household: Household,
    user: User,
    shop: ShoppingSession,
    items: list[ShoppingItem],
    store: str | None,
) -> TransactionView | None:
    """Close the session and record its bought items as one transaction. ``None`` when nothing
    was bought (the list is still closed, just with no expense)."""
    bought = [
        item for item in active_items(items) if item.bought and item.total_amount_minor is not None
    ]
    total = sum(int(item.total_amount_minor or 0) for item in bought)
    clean_store = " ".join((store or "").split())[:120] or None
    if total <= 0:
        await shopping_repo.close_session(
            session,
            shop,
            status=ShoppingSessionStatus.CLOSED,
            store=clean_store,
            transaction_id=None,
        )
        return None

    names = " ".join(item.name for item in bought)
    guessed = guess_category(names)
    slug = guessed.slug if guessed.slug != "lain-lain" else "belanja"
    category = await resolve(session, household.id, slug)
    account = await default_account(session, user)
    lines = [
        ExtractedItem(
            name=item.name,
            qty=Decimal(item.qty),
            unit_amount=item.unit_amount_minor,
            total_amount=int(item.total_amount_minor or 0),
        )
        for item in bought
    ]
    transaction = await tx_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=user.id,
        account_id=account.id,
        category_id=category.id,
        amount_minor=total,
        currency=household.currency,
        occurred_at=utcnow(),
        merchant=clean_store or "Belanja",
        note=f"Belanja {len(bought)} barang",
        source=TransactionSource.MANUAL,
        items=lines,
    )
    await shopping_repo.close_session(
        session,
        shop,
        status=ShoppingSessionStatus.CLOSED,
        store=clean_store,
        transaction_id=transaction.id,
    )
    return await tx_repo.to_view(session, transaction)


async def carry_over(
    session: AsyncSession,
    *,
    household: Household,
    user: User | None,
    items: list[ShoppingItem],
    chat_id: int | None,
) -> ShoppingSession:
    """Start the next open list with the items that were not bought this time."""
    leftover = unbought_items(items)
    shop = await shopping_repo.open_session(
        session,
        household_id=household.id,
        opened_by=user.id if user is not None else None,
        chat_id=chat_id,
    )
    for item in leftover:
        await shopping_repo.add_item(
            session,
            session_id=shop.id,
            name=item.name,
            qty=item.qty,
            added_by=user.id if user is not None else None,
        )
    return shop


def receipt_text(shop: ShoppingSession, items: list[ShoppingItem], household: Household) -> str:
    """The final text for the list message once the trip is closed."""
    bought = [
        item for item in active_items(items) if item.bought and item.total_amount_minor is not None
    ]
    total = sum(int(item.total_amount_minor or 0) for item in bought)
    currency = household.currency
    lines = ["🧾 <b>Belanja selesai</b>"]
    if bought:
        for item in bought:
            lines.append(
                f"• {escape(item.name)} — {format_amount(item.total_amount_minor or 0, currency)}"
            )
        lines.append("")
        lines.append(f"Total: <b>{format_amount(total, currency)}</b>")
        if shop.store:
            lines.append(f"Toko: {escape(shop.store)}")
        lines.append("")
        lines.append(
            "<i>Tercatat sebagai satu transaksi. Salah? Balas pesan catatannya atau ubah lewat "
            "/riwayat.</i>"
        )
    else:
        lines.append("Tidak ada barang yang dibeli, jadi tidak ada transaksi yang dibuat.")
    return "\n".join(lines)
