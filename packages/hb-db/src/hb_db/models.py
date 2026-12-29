"""The schema.

Rules that are easy to forget and expensive to fix later:

* money is ``BIGINT`` minor units plus a currency code — never a float, never a Decimal column;
* every timestamp is ``timestamptz`` and written in UTC (the household timezone is presentation);
* enums are stored as ``VARCHAR`` without a native PG type, so adding a value later is a model
  change, not an ``ALTER TYPE`` dance inside a transaction;
* every row that belongs to a household carries ``household_id``, so scoping is impossible to
  forget in a query;
* relationships are ``lazy="selectin"`` or not declared at all — async SQLAlchemy raises
  ``MissingGreenlet`` the moment something lazy-loads in a handler.
"""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, Relationship, SQLModel

from hb_core import (
    AccountKind,
    CategoryKind,
    DraftStatus,
    MemberRole,
    ShoppingSessionStatus,
    TransactionSource,
    TransactionStatus,
    utcnow,
)


def sa_enum(enum_cls: type[StrEnum], length: int = 16) -> Any:
    """A VARCHAR column that round-trips as the Python enum, without a native PG type."""
    from sqlalchemy import Enum as SAEnum

    return SAEnum(
        enum_cls,
        native_enum=False,
        create_constraint=False,
        length=length,
        values_callable=lambda members: [member.value for member in members],
        validate_strings=True,
    )


def ts_column(*, nullable: bool = False, onupdate: bool = False) -> Column[Any]:
    return Column(
        DateTime(timezone=True),
        nullable=nullable,
        server_default=func.now(),
        onupdate=utcnow if onupdate else None,
    )


class TimestampMixin(SQLModel):
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


# --------------------------------------------------------------------------- household


class Household(SQLModel, table=True):
    __tablename__ = "households"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field(max_length=80)
    currency: str = Field(default="IDR", max_length=3)
    timezone: str = Field(default="Asia/Jakarta", max_length=64)
    #: The one Telegram group linked with /hubungkan; reports and reminders go there.
    group_chat_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, unique=True, nullable=True)
    )
    #: /pengingat nyala|mati — the 20:00 "nothing recorded today" nudge.
    daily_nudge: bool = Field(
        default=True, sa_column=Column(Boolean, nullable=False, server_default=text("true"))
    )
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


class User(SQLModel, table=True):
    """A Telegram account bound to a household."""

    __tablename__ = "users"
    __table_args__ = (Index("ix_users_household", "household_id"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    telegram_id: int = Field(sa_column=Column(BigInteger, unique=True, nullable=False, index=True))
    display_name: str = Field(max_length=120)
    username: str | None = Field(default=None, max_length=64)
    household_id: UUID = Field(foreign_key="households.id", ondelete="CASCADE")
    role: MemberRole = Field(
        default=MemberRole.MEMBER, sa_column=Column(sa_enum(MemberRole), nullable=False)
    )
    default_account_id: UUID | None = Field(
        default=None, foreign_key="accounts.id", ondelete="SET NULL"
    )
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


class HouseholdInvite(SQLModel, table=True):
    """A six-digit, single-use, expiring code the owner hands out."""

    __tablename__ = "household_invites"
    __table_args__ = (
        Index("ix_invites_household", "household_id"),
        Index("ix_invites_expiry", "expires_at"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    code: str = Field(sa_column=Column(String(6), unique=True, nullable=False, index=True))
    household_id: UUID = Field(foreign_key="households.id", ondelete="CASCADE")
    role: MemberRole = Field(
        default=MemberRole.MEMBER, sa_column=Column(sa_enum(MemberRole), nullable=False)
    )
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    used_by: UUID | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    used_at: datetime | None = Field(default=None, sa_column=ts_column(nullable=True))
    attempts: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))


# --------------------------------------------------------------------------- ledger


class Account(SQLModel, table=True):
    __tablename__ = "accounts"
    __table_args__ = (UniqueConstraint("household_id", "name", name="uq_accounts_household_name"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    household_id: UUID = Field(foreign_key="households.id", ondelete="CASCADE", index=True)
    name: str = Field(max_length=60)
    kind: AccountKind = Field(
        default=AccountKind.CASH, sa_column=Column(sa_enum(AccountKind), nullable=False)
    )
    currency: str = Field(default="IDR", max_length=3)
    opening_balance_minor: int = Field(default=0, sa_column=Column(BigInteger, nullable=False))
    is_archived: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


class Category(SQLModel, table=True):
    """Global categories have ``household_id = NULL``; a household may add its own."""

    __tablename__ = "categories"
    __table_args__ = (
        Index(
            "uq_categories_household_slug",
            "household_id",
            "slug",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    household_id: UUID | None = Field(default=None, foreign_key="households.id", ondelete="CASCADE")
    slug: str = Field(max_length=40)
    name: str = Field(max_length=60)
    kind: CategoryKind = Field(sa_column=Column(sa_enum(CategoryKind, length=10), nullable=False))
    icon: str = Field(default="📦", max_length=8)
    parent_id: UUID | None = Field(default=None, foreign_key="categories.id")
    is_system: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


class Transaction(SQLModel, table=True):
    __tablename__ = "transactions"
    __table_args__ = (
        Index("ix_transactions_household_occurred_at", "household_id", "occurred_at"),
        Index("ix_transactions_household_category", "household_id", "category_id"),
        Index("ix_transactions_household_created_by", "household_id", "created_by"),
        Index("ix_transactions_recurring_bill", "recurring_bill_id"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    household_id: UUID = Field(foreign_key="households.id", ondelete="CASCADE")
    created_by: UUID = Field(foreign_key="users.id", ondelete="CASCADE")
    account_id: UUID = Field(foreign_key="accounts.id")
    category_id: UUID = Field(foreign_key="categories.id")
    #: Set when a recurring bill was paid through its reminder; NULL for everything else.
    recurring_bill_id: UUID | None = Field(
        default=None, foreign_key="recurring_bills.id", ondelete="SET NULL"
    )
    amount_minor: int = Field(sa_column=Column(BigInteger, nullable=False))
    currency: str = Field(default="IDR", max_length=3)
    occurred_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    merchant: str | None = Field(default=None, max_length=120)
    note: str | None = Field(default=None, max_length=500)
    source: TransactionSource = Field(
        default=TransactionSource.MANUAL,
        sa_column=Column(sa_enum(TransactionSource), nullable=False),
    )
    status: TransactionStatus = Field(
        default=TransactionStatus.CONFIRMED,
        sa_column=Column(sa_enum(TransactionStatus), nullable=False),
    )
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())
    updated_at: datetime = Field(default_factory=utcnow, sa_column=ts_column(onupdate=True))

    # Deliberately the only relationship in the schema: receipts are always shown with their
    # items. `selectin` means it is loaded with the query, never lazily in a handler.
    items: list["TransactionItem"] = Relationship(
        sa_relationship_kwargs={"lazy": "selectin", "cascade": "all, delete-orphan"}
    )


class TransactionItem(SQLModel, table=True):
    __tablename__ = "transaction_items"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    transaction_id: UUID = Field(foreign_key="transactions.id", ondelete="CASCADE", index=True)
    name: str = Field(max_length=120)
    qty: Decimal = Field(default=Decimal(1), sa_column=Column(Numeric(12, 3), nullable=False))
    unit_amount_minor: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    total_amount_minor: int = Field(default=0, sa_column=Column(BigInteger, nullable=False))
    position: int = Field(default=0)


class Attachment(SQLModel, table=True):
    __tablename__ = "attachments"
    __table_args__ = (Index("ix_attachments_transaction", "transaction_id"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    transaction_id: UUID | None = Field(
        default=None, foreign_key="transactions.id", ondelete="CASCADE"
    )
    telegram_file_id: str = Field(max_length=255)
    telegram_file_unique_id: str | None = Field(default=None, max_length=255)
    #: sha256 of the downloaded bytes — the duplicate-receipt guard.
    sha256: str = Field(sa_column=Column(String(64), unique=True, nullable=False, index=True))
    mime: str = Field(default="image/jpeg", max_length=80)
    size_bytes: int = Field(default=0, sa_column=Column(Integer, nullable=False))
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


class TransactionEdit(SQLModel, table=True):
    """Who changed what, and what it looked like before. Any member may edit; this is the record."""

    __tablename__ = "transaction_edits"
    __table_args__ = (Index("ix_transaction_edits_transaction", "transaction_id"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    transaction_id: UUID = Field(foreign_key="transactions.id", ondelete="CASCADE")
    # Nullable on purpose: a member who leaves is deleted, and the audit row should outlive them.
    edited_by: UUID | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    original_author_id: UUID | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )
    before: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    after: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    reason: str | None = Field(default=None, max_length=200)
    edited_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


# --------------------------------------------------------------------------- extraction


class Draft(SQLModel, table=True):
    """A pending extraction shown to the user as a message with a keyboard."""

    __tablename__ = "drafts"
    __table_args__ = (
        Index("ix_drafts_pending", "status", "expires_at"),
        Index("ix_drafts_chat_message", "chat_id", "message_id"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    household_id: UUID = Field(foreign_key="households.id", ondelete="CASCADE")
    user_id: UUID = Field(foreign_key="users.id", ondelete="CASCADE")
    chat_id: int = Field(sa_column=Column(BigInteger, nullable=False))
    message_id: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    #: Drafts created from one multi-line message share a batch id, so "save all" is one action.
    batch_id: UUID | None = Field(default=None, index=True)
    #: The transaction this draft became. A reply to the saved message finds it through here
    #: ("correct by replying").
    transaction_id: UUID | None = Field(
        default=None, foreign_key="transactions.id", ondelete="SET NULL"
    )
    payload: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    confidence: float = Field(default=0.5, sa_column=Column(Float, nullable=False))
    status: DraftStatus = Field(
        default=DraftStatus.PENDING, sa_column=Column(sa_enum(DraftStatus), nullable=False)
    )
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))


class Extraction(SQLModel, table=True):
    """Audit trail of every model call — provider, latency, tokens, raw output."""

    __tablename__ = "extractions"
    __table_args__ = (Index("ix_extractions_created_at", "created_at"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    draft_id: UUID | None = Field(default=None, foreign_key="drafts.id", ondelete="SET NULL")
    provider: str = Field(max_length=40)
    model: str = Field(max_length=80)
    capability: str = Field(max_length=40)
    latency_ms: int = Field(default=0)
    tokens_in: int = Field(default=0)
    tokens_out: int = Field(default=0)
    raw_response: dict[str, Any] | None = Field(
        default=None, sa_column=Column(JSONB, nullable=True)
    )
    validation_error: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    fell_back_from: str | None = Field(default=None, max_length=80)
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


# --------------------------------------------------------------------------- reporting


class Budget(SQLModel, table=True):
    __tablename__ = "budgets"
    __table_args__ = (
        UniqueConstraint(
            "household_id", "category_id", "period", name="uq_budgets_household_category_period"
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    household_id: UUID = Field(foreign_key="households.id", ondelete="CASCADE")
    category_id: UUID = Field(foreign_key="categories.id", ondelete="CASCADE")
    period: str = Field(max_length=7)  # YYYY-MM
    limit_minor: int = Field(sa_column=Column(BigInteger, nullable=False))
    currency: str = Field(default="IDR", max_length=3)
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


class ReportDelivery(SQLModel, table=True):
    """One row per (household, month) that has been delivered — the cron's idempotency key."""

    __tablename__ = "report_deliveries"

    household_id: UUID = Field(foreign_key="households.id", ondelete="CASCADE", primary_key=True)
    #: A month ("2026-10"), week ("week:2026-W52"), year ("year:2026"), nudge date, bill reminder…
    period: str = Field(max_length=64, primary_key=True)
    sent_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


# --------------------------------------------------------------------------- recurring bills
class RecurringBill(SQLModel, table=True):
    """A monthly bill: reminder the day before and on the due date until it is paid."""

    __tablename__ = "recurring_bills"
    __table_args__ = (
        UniqueConstraint("household_id", "name", name="uq_recurring_bills_household_name"),
        Index("ix_recurring_bills_household", "household_id"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    household_id: UUID = Field(foreign_key="households.id", ondelete="CASCADE")
    name: str = Field(max_length=80)
    amount_minor: int = Field(sa_column=Column(BigInteger, nullable=False))
    category_id: UUID = Field(foreign_key="categories.id")
    #: 1..31; a day past the end of a short month means the last day of that month.
    day_of_month: int = Field(sa_column=Column(Integer, nullable=False))
    active: bool = Field(
        default=True, sa_column=Column(Boolean, nullable=False, server_default=text("true"))
    )
    created_by: UUID | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


# --------------------------------------------------------------------------- shopping list
class ShoppingSession(SQLModel, table=True):
    """One shopping trip's list; a household has at most one open session."""

    __tablename__ = "shopping_sessions"
    __table_args__ = (
        Index(
            "uq_shopping_sessions_open",
            "household_id",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        Index("ix_shopping_sessions_household", "household_id"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    household_id: UUID = Field(foreign_key="households.id", ondelete="CASCADE")
    status: ShoppingSessionStatus = Field(
        default=ShoppingSessionStatus.OPEN,
        sa_column=Column(sa_enum(ShoppingSessionStatus), nullable=False),
    )
    opened_by: UUID | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    opened_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())
    closed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    store: str | None = Field(default=None, max_length=120)
    transaction_id: UUID | None = Field(
        default=None, foreign_key="transactions.id", ondelete="SET NULL"
    )
    chat_id: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    message_id: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))


class ShoppingItem(SQLModel, table=True):
    __tablename__ = "shopping_items"
    __table_args__ = (Index("ix_shopping_items_session", "session_id"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    session_id: UUID = Field(foreign_key="shopping_sessions.id", ondelete="CASCADE")
    name: str = Field(max_length=120)
    qty: Decimal = Field(default=Decimal(1), sa_column=Column(Numeric(12, 3), nullable=False))
    unit_amount_minor: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    total_amount_minor: int | None = Field(
        default=None, sa_column=Column(BigInteger, nullable=True)
    )
    bought: bool = Field(
        default=False, sa_column=Column(Boolean, nullable=False, server_default=text("false"))
    )
    removed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    added_by: UUID | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    position: int = Field(default=0)
    created_at: datetime = Field(default_factory=utcnow, sa_column=ts_column())


ALL_TABLES = (
    Household,
    User,
    HouseholdInvite,
    Account,
    Category,
    Transaction,
    TransactionItem,
    Attachment,
    TransactionEdit,
    Draft,
    Extraction,
    Budget,
    ReportDelivery,
    RecurringBill,
    ShoppingItem,
    ShoppingSession,
)
