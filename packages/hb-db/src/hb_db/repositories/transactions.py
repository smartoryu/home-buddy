"""The ledger: writes, edits with attribution, and the aggregations reports are made of."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import (
    CategoryKind,
    ExtractedItem,
    MonthPeriod,
    PeriodLike,
    TransactionSource,
    TransactionStatus,
    format_amount,
    split_amount,
    utcnow,
)
from hb_db.models import (
    Account,
    Attachment,
    Budget,
    Category,
    Transaction,
    TransactionEdit,
    TransactionItem,
    User,
)
from hb_db.repositories.views import (
    BudgetStatus,
    CategoryTotal,
    ExportRow,
    MemberTotal,
    MerchantTotal,
    MonthSummary,
    TransactionView,
)

CONFIRMED = TransactionStatus.CONFIRMED


# --------------------------------------------------------------------------- writes


def _item_rows(items: Iterable[ExtractedItem]) -> list[TransactionItem]:
    return [
        # ``transaction_id`` is populated by the relationship on flush; mypy cannot see that.
        TransactionItem(  # type: ignore[call-arg]
            name=item.name[:120],
            qty=item.qty,
            unit_amount_minor=item.unit_amount,
            total_amount_minor=item.total_amount,
            position=index,
        )
        for index, item in enumerate(items)
    ]


async def create_transaction(
    session: AsyncSession,
    *,
    household_id: UUID,
    created_by: UUID,
    account_id: UUID,
    category_id: UUID,
    amount_minor: int,
    currency: str,
    occurred_at: datetime,
    merchant: str | None = None,
    note: str | None = None,
    source: TransactionSource = TransactionSource.MANUAL,
    items: Sequence[ExtractedItem] = (),
    recurring_bill_id: UUID | None = None,
) -> Transaction:
    transaction = Transaction(
        household_id=household_id,
        created_by=created_by,
        account_id=account_id,
        category_id=category_id,
        amount_minor=amount_minor,
        currency=currency,
        occurred_at=occurred_at,
        merchant=merchant,
        note=note,
        source=source,
        status=TransactionStatus.CONFIRMED,
        recurring_bill_id=recurring_bill_id,
        items=_item_rows(items),
    )
    session.add(transaction)
    await session.flush()
    return transaction


async def get_transaction(
    session: AsyncSession, transaction_id: UUID, household_id: UUID
) -> Transaction | None:
    """Always household-scoped — there is no unscoped fetch on purpose."""
    result = await session.execute(
        select(Transaction).where(
            Transaction.id == transaction_id, Transaction.household_id == household_id
        )
    )
    return result.scalar_one_or_none()


async def latest_for_member(
    session: AsyncSession, household_id: UUID, user_id: UUID
) -> Transaction | None:
    result = await session.execute(
        select(Transaction)
        .where(
            Transaction.household_id == household_id,
            Transaction.created_by == user_id,
            Transaction.status == CONFIRMED,
        )
        .order_by(Transaction.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def count_for_household(session: AsyncSession, household_id: UUID) -> int:
    """Used before letting an owner leave: a household with history is not disposable."""
    result = await session.execute(
        select(func.count(Transaction.id)).where(Transaction.household_id == household_id)
    )
    return int(result.scalar_one())


async def count_for_user(session: AsyncSession, user_id: UUID) -> int:
    """Anyone who has written to the ledger cannot simply be deleted."""
    result = await session.execute(
        select(func.count(Transaction.id)).where(Transaction.created_by == user_id)
    )
    return int(result.scalar_one())


async def list_recent(
    session: AsyncSession, household_id: UUID, *, limit: int = 10
) -> list[Transaction]:
    result = await session.execute(
        select(Transaction)
        .where(Transaction.household_id == household_id, Transaction.status == CONFIRMED)
        .order_by(Transaction.occurred_at.desc(), Transaction.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars())


async def _names_for(session: AsyncSession, transaction: Transaction) -> tuple[str, str]:
    category = await session.get(Category, transaction.category_id)
    account = await session.get(Account, transaction.account_id)
    return (
        category.slug if category else "lain-lain",
        account.name if account else "-",
    )


def _snapshot(
    transaction: Transaction, category_slug: str, account_name: str = "-"
) -> dict[str, object]:
    return {
        "account": account_name,
        "amount_minor": transaction.amount_minor,
        "currency": transaction.currency,
        "occurred_at": transaction.occurred_at.isoformat(),
        "merchant": transaction.merchant,
        "note": transaction.note,
        "category_slug": category_slug,
        "status": transaction.status.value
        if isinstance(transaction.status, TransactionStatus)
        else str(transaction.status),
    }


async def update_transaction(
    session: AsyncSession,
    transaction: Transaction,
    *,
    editor: User,
    reason: str | None = None,
    clear: tuple[str, ...] = (),
    **changes: object,
) -> TransactionEdit | None:
    """Apply field changes and record who did it.

    Returns ``None`` when nothing actually changed, otherwise the audit row. The caller is
    responsible for notifying the original author (the bot does that, not the database layer).

    ``None`` values are ignored, so a field can only be emptied by naming it in ``clear``
    (``clear=("note",)``).
    """
    category_slug, account_name = await _names_for(session, transaction)
    before = _snapshot(transaction, category_slug, account_name)

    applied = False
    for field in clear:
        if hasattr(transaction, field) and getattr(transaction, field) is not None:
            setattr(transaction, field, None)
            applied = True
    for field, value in changes.items():
        if value is None or not hasattr(transaction, field):
            continue
        if getattr(transaction, field) != value:
            setattr(transaction, field, value)
            applied = True

    if not applied:
        return None

    transaction.updated_at = utcnow()
    session.add(transaction)
    await session.flush()

    new_slug, new_account = await _names_for(session, transaction)
    after = _snapshot(transaction, new_slug, new_account)

    edit = TransactionEdit(
        transaction_id=transaction.id,
        edited_by=editor.id,
        original_author_id=transaction.created_by,
        before=before,
        after=after,
        reason=reason,
    )
    session.add(edit)
    await session.flush()
    return edit


async def void_transaction(
    session: AsyncSession, transaction: Transaction, *, editor: User, reason: str | None = None
) -> TransactionEdit | None:
    return await update_transaction(
        session, transaction, editor=editor, reason=reason, status=TransactionStatus.VOID
    )


async def recent_edits_for_household(
    session: AsyncSession, household_id: UUID, *, limit: int = 5
) -> list[tuple[TransactionEdit, Transaction]]:
    result = await session.execute(
        select(TransactionEdit, Transaction)
        .join(Transaction, Transaction.id == TransactionEdit.transaction_id)
        .where(Transaction.household_id == household_id)
        .order_by(TransactionEdit.edited_at.desc())
        .limit(limit)
    )
    return [(row[0], row[1]) for row in result.all()]


async def history(session: AsyncSession, transaction_id: UUID) -> list[TransactionEdit]:
    result = await session.execute(
        select(TransactionEdit)
        .where(TransactionEdit.transaction_id == transaction_id)
        .order_by(TransactionEdit.edited_at)
    )
    return list(result.scalars())


# --------------------------------------------------------------------------- attachments


async def find_by_sha(session: AsyncSession, sha256: str) -> Attachment | None:
    result = await session.execute(select(Attachment).where(Attachment.sha256 == sha256))
    return result.scalar_one_or_none()


async def attach_receipt(
    session: AsyncSession,
    *,
    transaction_id: UUID | None,
    telegram_file_id: str,
    telegram_file_unique_id: str | None,
    sha256: str,
    mime: str = "image/jpeg",
    size_bytes: int = 0,
) -> Attachment:
    attachment = Attachment(
        transaction_id=transaction_id,
        telegram_file_id=telegram_file_id[:255],
        telegram_file_unique_id=telegram_file_unique_id[:255] if telegram_file_unique_id else None,
        sha256=sha256,
        mime=mime[:80],
        size_bytes=size_bytes,
    )
    session.add(attachment)
    await session.flush()
    return attachment


# --------------------------------------------------------------------------- views


async def to_view(session: AsyncSession, transaction: Transaction) -> TransactionView:
    category = await session.get(Category, transaction.category_id)
    account = await session.get(Account, transaction.account_id)
    member = await session.get(User, transaction.created_by)
    return TransactionView(
        id=transaction.id,
        amount_minor=transaction.amount_minor,
        currency=transaction.currency,
        occurred_at=transaction.occurred_at,
        merchant=transaction.merchant,
        note=transaction.note,
        category_slug=category.slug if category else "lain-lain",
        category_name=category.name if category else "Lain-lain",
        category_icon=category.icon if category else "📦",
        category_kind=category.kind.value if category else CategoryKind.EXPENSE.value,
        account_id=transaction.account_id,
        account_name=account.name if account else "-",
        created_by=transaction.created_by,
        member_name=member.display_name if member else "-",
        source=transaction.source.value
        if isinstance(transaction.source, TransactionSource)
        else str(transaction.source),
        status=transaction.status.value
        if isinstance(transaction.status, TransactionStatus)
        else str(transaction.status),
        items=[(item.name, item.total_amount_minor) for item in transaction.items],
    )


async def views_recent(
    session: AsyncSession, household_id: UUID, *, limit: int = 10
) -> list[TransactionView]:
    return [
        await to_view(session, tx) for tx in await list_recent(session, household_id, limit=limit)
    ]


# --------------------------------------------------------------------------- aggregation


async def category_totals(
    session: AsyncSession,
    household_id: UUID,
    period: PeriodLike,
    *,
    kind: CategoryKind = CategoryKind.EXPENSE,
    tz_name: str = "Asia/Jakarta",
) -> list[CategoryTotal]:
    statement = (
        select(
            Category.id,
            Category.slug,
            Category.name,
            Category.icon,
            func.sum(Transaction.amount_minor),
            func.count(Transaction.id),
        )
        .join(Category, Category.id == Transaction.category_id)
        .where(
            Transaction.household_id == household_id,
            Transaction.status == CONFIRMED,
            Category.kind == kind,
        )
    )
    start, end = period.bounds_utc(tz_name)
    statement = statement.where(Transaction.occurred_at >= start, Transaction.occurred_at < end)
    statement = statement.group_by(Category.id, Category.slug, Category.name, Category.icon)
    statement = statement.order_by(func.sum(Transaction.amount_minor).desc())
    result = await session.execute(statement)
    return [
        CategoryTotal(
            category_id=row[0],
            slug=row[1],
            name=row[2],
            icon=row[3],
            total_minor=int(row[4] or 0),
            count=int(row[5] or 0),
        )
        for row in result.all()
    ]


async def member_totals(
    session: AsyncSession,
    household_id: UUID,
    period: PeriodLike,
    *,
    kind: CategoryKind = CategoryKind.EXPENSE,
    tz_name: str = "Asia/Jakarta",
) -> list[MemberTotal]:
    """Spend per member. Expenses by default — an income row is not a contribution to spend."""
    start, end = period.bounds_utc(tz_name)
    result = await session.execute(
        select(
            User.id,
            User.display_name,
            func.sum(Transaction.amount_minor),
            func.count(Transaction.id),
        )
        .join(User, User.id == Transaction.created_by)
        .join(Category, Category.id == Transaction.category_id)
        .where(
            Transaction.household_id == household_id,
            Transaction.status == CONFIRMED,
            Category.kind == kind,
            Transaction.occurred_at >= start,
            Transaction.occurred_at < end,
        )
        .group_by(User.id, User.display_name)
        .order_by(func.sum(Transaction.amount_minor).desc())
    )
    return [
        MemberTotal(
            user_id=row[0], name=row[1], total_minor=int(row[2] or 0), count=int(row[3] or 0)
        )
        for row in result.all()
    ]


async def merchant_totals(
    session: AsyncSession,
    household_id: UUID,
    period: PeriodLike,
    *,
    kind: CategoryKind = CategoryKind.EXPENSE,
    limit: int = 5,
    tz_name: str = "Asia/Jakarta",
) -> list[MerchantTotal]:
    start, end = period.bounds_utc(tz_name)
    result = await session.execute(
        select(Transaction.merchant, func.sum(Transaction.amount_minor), func.count(Transaction.id))
        .join(Category, Category.id == Transaction.category_id)
        .where(
            Transaction.household_id == household_id,
            Transaction.status == CONFIRMED,
            Category.kind == kind,
            Transaction.merchant.is_not(None),
            Transaction.occurred_at >= start,
            Transaction.occurred_at < end,
        )
        .group_by(Transaction.merchant)
        .order_by(func.sum(Transaction.amount_minor).desc())
        .limit(limit)
    )
    return [
        MerchantTotal(merchant=row[0] or "-", total_minor=int(row[1] or 0), count=int(row[2] or 0))
        for row in result.all()
    ]


async def summary(
    session: AsyncSession,
    household_id: UUID,
    period: PeriodLike,
    *,
    tz_name: str = "Asia/Jakarta",
) -> MonthSummary:
    start, end = period.bounds_utc(tz_name)
    result = await session.execute(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (Category.kind == CategoryKind.EXPENSE, Transaction.amount_minor),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (Category.kind == CategoryKind.INCOME, Transaction.amount_minor),
                        else_=0,
                    )
                ),
                0,
            ),
            func.count(Transaction.id),
        )
        .join(Category, Category.id == Transaction.category_id)
        .where(
            Transaction.household_id == household_id,
            Transaction.status == CONFIRMED,
            Transaction.occurred_at >= start,
            Transaction.occurred_at < end,
        )
    )
    row = result.one()
    return MonthSummary(
        period=period.key,
        expense_minor=int(row[0] or 0),
        income_minor=int(row[1] or 0),
        count=int(row[2] or 0),
    )


async def sum_expenses_between(
    session: AsyncSession,
    household_id: UUID,
    *,
    start: datetime,
    end: datetime,
) -> int:
    """Total spend in an arbitrary window — used by "today" and "this week" stats."""
    result = await session.execute(
        select(func.coalesce(func.sum(Transaction.amount_minor), 0))
        .join(Category, Category.id == Transaction.category_id)
        .where(
            Transaction.household_id == household_id,
            Transaction.status == CONFIRMED,
            Category.kind == CategoryKind.EXPENSE,
            Transaction.occurred_at >= start,
            Transaction.occurred_at < end,
        )
    )
    return int(result.scalar_one())


async def budget_status(
    session: AsyncSession,
    household_id: UUID,
    period: MonthPeriod,
    *,
    tz_name: str = "Asia/Jakarta",
) -> list[BudgetStatus]:
    start, end = period.bounds_utc(tz_name)
    spent = (
        select(
            Transaction.category_id.label("category_id"),
            func.sum(Transaction.amount_minor).label("spent"),
        )
        .where(
            Transaction.household_id == household_id,
            Transaction.status == CONFIRMED,
            Transaction.occurred_at >= start,
            Transaction.occurred_at < end,
        )
        .group_by(Transaction.category_id)
        .subquery()
    )
    result = await session.execute(
        select(
            Budget.category_id,
            Category.slug,
            Category.name,
            Category.icon,
            Budget.limit_minor,
            func.coalesce(spent.c.spent, 0),
            Budget.currency,
        )
        .join(Category, Category.id == Budget.category_id)
        .outerjoin(spent, spent.c.category_id == Budget.category_id)
        .where(Budget.household_id == household_id, Budget.period == period.key)
        .order_by(Budget.limit_minor.desc())
    )
    return [
        BudgetStatus(
            category_id=row[0],
            slug=row[1],
            name=row[2],
            icon=row[3],
            limit_minor=int(row[4]),
            spent_minor=int(row[5] or 0),
            currency=row[6],
        )
        for row in result.all()
    ]


def _csv_amount(amount_minor: int, currency: str) -> str:
    whole, cents = split_amount(amount_minor, currency)
    return f"{whole}.{cents:02d}" if cents else str(whole)


async def export_rows(
    session: AsyncSession,
    household_id: UUID,
    period: MonthPeriod,
    *,
    tz_name: str = "Asia/Jakarta",
) -> list[ExportRow]:
    from hb_core import to_local

    start, end = period.bounds_utc(tz_name)
    result = await session.execute(
        select(
            Transaction,
            Category.slug,
            Category.name,
            Account.name,
            User.display_name,
            Attachment.telegram_file_id,
        )
        .join(Category, Category.id == Transaction.category_id)
        .join(Account, Account.id == Transaction.account_id)
        .join(User, User.id == Transaction.created_by)
        .outerjoin(Attachment, Attachment.transaction_id == Transaction.id)
        .where(
            Transaction.household_id == household_id,
            Transaction.status == CONFIRMED,
            Transaction.occurred_at >= start,
            Transaction.occurred_at < end,
        )
        .order_by(Transaction.occurred_at)
    )
    rows: list[ExportRow] = []
    for transaction, _slug, name, account_name, member_name, file_id in result.all():
        local = to_local(transaction.occurred_at, tz_name)
        rows.append(
            ExportRow(
                date=local.date().isoformat(),
                time=local.strftime("%H:%M"),
                amount=_csv_amount(transaction.amount_minor, transaction.currency),
                currency=transaction.currency,
                kind="pengeluaran",
                category=name,
                merchant=transaction.merchant or "",
                account=account_name,
                member=member_name,
                note=transaction.note or "",
                source=str(transaction.source),
                receipt_file_id=file_id or "",
                transaction_id=str(transaction.id),
            )
        )
    return rows


def format_line(transaction: TransactionView) -> str:
    """One line of a report or a receipt confirmation."""
    amount = format_amount(transaction.amount_minor, transaction.currency)
    return (
        f"{transaction.category_icon} {amount}"
        f" · {transaction.merchant or transaction.category_name}"
        f" · {transaction.member_name}"
    )


# --------------------------------------------------------------------------- search & periods


def _escape_like(text: str) -> str:
    """Literal ``%`` and ``_`` in a search term must not act as wildcards."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def search_transactions(
    session: AsyncSession,
    household_id: UUID,
    *,
    text: str | None = None,
    min_amount: int | None = None,
    max_amount: int | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 15,
) -> tuple[list[Transaction], int, int]:
    """Search confirmed transactions. Returns ``(newest rows, total_minor of all matches, count)``.

    ``text`` matches merchant, note or category name (case-insensitive, literal). The total and
    count cover every match, not just the ``limit`` rows returned.
    """
    conditions = [
        Transaction.household_id == household_id,
        Transaction.status == TransactionStatus.CONFIRMED,
    ]
    if text and text.strip():
        pattern = f"%{_escape_like(text.strip())}%"
        conditions.append(
            Category.name.ilike(pattern, escape="\\")
            | Transaction.merchant.ilike(pattern, escape="\\")
            | Transaction.note.ilike(pattern, escape="\\")
        )
    if min_amount is not None:
        conditions.append(Transaction.amount_minor >= min_amount)
    if max_amount is not None:
        conditions.append(Transaction.amount_minor <= max_amount)
    if start is not None:
        conditions.append(Transaction.occurred_at >= start)
    if end is not None:
        conditions.append(Transaction.occurred_at < end)

    matching = select(Transaction.id).join(Category, Category.id == Transaction.category_id)
    matching = matching.where(*conditions)
    rows = await session.execute(
        select(Transaction)
        .join(Category, Category.id == Transaction.category_id)
        .where(*conditions)
        .order_by(Transaction.occurred_at.desc(), Transaction.created_at.desc())
        .limit(limit)
    )
    totals = await session.execute(
        select(func.count(), func.coalesce(func.sum(Transaction.amount_minor), 0)).where(
            Transaction.id.in_(matching)
        )
    )
    count, total_minor = totals.one()
    return list(rows.scalars()), int(total_minor or 0), int(count or 0)


async def category_stats(
    session: AsyncSession,
    household_id: UUID,
    period: PeriodLike,
    category_id: UUID,
    *,
    tz_name: str = "Asia/Jakarta",
) -> tuple[int, int]:
    """``(total_minor, count)`` of confirmed transactions in one category and period."""
    start, end = period.bounds_utc(tz_name)
    result = await session.execute(
        select(
            func.coalesce(func.sum(Transaction.amount_minor), 0), func.count(Transaction.id)
        ).where(
            Transaction.household_id == household_id,
            Transaction.status == CONFIRMED,
            Transaction.category_id == category_id,
            Transaction.occurred_at >= start,
            Transaction.occurred_at < end,
        )
    )
    total, count = result.one()
    return int(total or 0), int(count or 0)


async def category_merchant_totals(
    session: AsyncSession,
    household_id: UUID,
    period: PeriodLike,
    category_id: UUID,
    *,
    tz_name: str = "Asia/Jakarta",
) -> list[MerchantTotal]:
    """Stores/items inside one category, biggest first.

    The merchant field holds whatever was typed ("Starbucks", "starbucks ", "Galon"), so names are
    merged ignoring case and surrounding spaces; the spelling shown is the one used most often
    (ties: the one that sorts first as plain text, so it does not depend on the database
    collation). With no store the note is used as the name; with neither: one "Tanpa nama" row.
    """
    start, end = period.bounds_utc(tz_name)
    # The note is the fallback label when no store was typed ("cuci mobil"): it says more than
    # a row of "Tanpa nama". Entries with neither share one row.
    spelled = func.trim(
        func.coalesce(
            func.nullif(func.trim(Transaction.merchant), ""),
            func.nullif(func.trim(Transaction.note), ""),
            "",
        )
    )
    result = await session.execute(
        select(
            spelled,
            func.sum(Transaction.amount_minor),
            func.count(Transaction.id),
        )
        .where(
            Transaction.household_id == household_id,
            Transaction.status == CONFIRMED,
            Transaction.category_id == category_id,
            Transaction.occurred_at >= start,
            Transaction.occurred_at < end,
        )
        .group_by(spelled)
    )
    merged: dict[str, list[tuple[str, int, int]]] = {}
    for name, total, count in result.all():
        merged.setdefault(str(name).lower(), []).append(
            (str(name), int(total or 0), int(count or 0))
        )

    rows: list[MerchantTotal] = []
    for spellings in merged.values():
        shown = min(spellings, key=lambda item: (-item[2], item[0]))[0]
        rows.append(
            MerchantTotal(
                merchant=shown or "Tanpa nama",
                total_minor=sum(item[1] for item in spellings),
                count=sum(item[2] for item in spellings),
            )
        )
    rows.sort(key=lambda row: (-row.total_minor, row.merchant.lower()))
    return rows


async def largest_in_category(
    session: AsyncSession,
    household_id: UUID,
    period: PeriodLike,
    category_id: UUID,
    *,
    limit: int = 3,
    tz_name: str = "Asia/Jakarta",
) -> list[Transaction]:
    start, end = period.bounds_utc(tz_name)
    result = await session.execute(
        select(Transaction)
        .where(
            Transaction.household_id == household_id,
            Transaction.status == CONFIRMED,
            Transaction.category_id == category_id,
            Transaction.occurred_at >= start,
            Transaction.occurred_at < end,
        )
        .order_by(Transaction.amount_minor.desc(), Transaction.occurred_at.desc())
        .limit(limit)
    )
    return list(result.scalars())


async def largest_expense(
    session: AsyncSession, household_id: UUID, *, start: datetime, end: datetime
) -> Transaction | None:
    """The single biggest confirmed expense in a window (the year-in-review's biggest entry)."""
    result = await session.execute(
        select(Transaction)
        .join(Category, Category.id == Transaction.category_id)
        .where(
            Transaction.household_id == household_id,
            Transaction.status == TransactionStatus.CONFIRMED,
            Category.kind == CategoryKind.EXPENSE,
            Transaction.occurred_at >= start,
            Transaction.occurred_at < end,
        )
        .order_by(Transaction.amount_minor.desc(), Transaction.occurred_at.desc())
        .limit(1)
    )
    found: Transaction | None = result.scalars().first()
    return found


async def count_recorded_between(
    session: AsyncSession,
    household_id: UUID,
    *,
    start: datetime,
    end: datetime,
) -> int:
    """Confirmed transactions recorded (created) in a window — the daily nudge asks."""
    result = await session.execute(
        select(func.count())
        .select_from(Transaction)
        .where(
            Transaction.household_id == household_id,
            Transaction.status == TransactionStatus.CONFIRMED,
            Transaction.created_at >= start,
            Transaction.created_at < end,
        )
    )
    return int(result.scalar_one())


async def bill_paid_between(
    session: AsyncSession,
    household_id: UUID,
    bill_id: UUID,
    *,
    start: datetime,
    end: datetime,
) -> bool:
    """Whether a recurring bill has a confirmed transaction in the window (one billing month)."""
    result = await session.execute(
        select(Transaction.id)
        .where(
            Transaction.household_id == household_id,
            Transaction.recurring_bill_id == bill_id,
            Transaction.status == TransactionStatus.CONFIRMED,
            Transaction.occurred_at >= start,
            Transaction.occurred_at < end,
        )
        .limit(1)
    )
    return result.scalar_one_or_none() is not None
