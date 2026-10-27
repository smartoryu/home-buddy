"""Read models returned by the repositories.

Plain dataclasses rather than SQLModel rows: the bot renders these, the CSV writer serialises
them, and neither should be able to accidentally mutate a ledger row.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class CategoryTotal:
    category_id: UUID
    slug: str
    name: str
    icon: str
    total_minor: int
    count: int

    @property
    def label(self) -> str:
        return f"{self.icon} {self.name}"


@dataclass(frozen=True, slots=True)
class MemberTotal:
    user_id: UUID
    name: str
    total_minor: int
    count: int


@dataclass(frozen=True, slots=True)
class MerchantTotal:
    merchant: str
    total_minor: int
    count: int


@dataclass(frozen=True, slots=True)
class MonthSummary:
    period: str
    expense_minor: int = 0
    income_minor: int = 0
    count: int = 0

    @property
    def net_minor(self) -> int:
        return self.income_minor - self.expense_minor


@dataclass(frozen=True, slots=True)
class BudgetStatus:
    category_id: UUID
    slug: str
    name: str
    icon: str
    limit_minor: int
    spent_minor: int
    currency: str = "IDR"

    @property
    def remaining_minor(self) -> int:
        return self.limit_minor - self.spent_minor

    @property
    def share(self) -> float:
        return self.spent_minor / self.limit_minor if self.limit_minor else 0.0

    @property
    def over_budget(self) -> bool:
        return self.spent_minor > self.limit_minor


@dataclass(frozen=True, slots=True)
class ExportRow:
    """One CSV line. Column order is part of the contract — see ``CSV_COLUMNS``."""

    date: str
    time: str
    amount: str
    currency: str
    kind: str
    category: str
    merchant: str
    account: str
    member: str
    note: str
    source: str
    receipt_file_id: str
    transaction_id: str


CSV_COLUMNS: tuple[str, ...] = (
    "date",
    "time",
    "amount",
    "currency",
    "kind",
    "category",
    "merchant",
    "account",
    "member",
    "note",
    "source",
    "receipt_file_id",
    "transaction_id",
)


@dataclass(slots=True)
class TransactionView:
    """A transaction flattened with the names a message needs."""

    id: UUID
    amount_minor: int
    currency: str
    occurred_at: datetime
    merchant: str | None
    note: str | None
    category_slug: str
    category_name: str
    category_icon: str
    category_kind: str
    account_id: UUID
    account_name: str
    created_by: UUID
    member_name: str
    source: str
    status: str
    items: list[tuple[str, int]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class DraftView:
    id: UUID
    household_id: UUID
    user_id: UUID
    chat_id: int
    message_id: int | None
    payload: dict[str, object]
    confidence: float
    status: str
