"""Domain models shared by the bot, the database and the AI layer.

These are the *contract*. The AI is asked to produce :class:`ExtractedTransaction`; the bot stores
it in ``drafts.payload``; the confirm handler copies it into the ledger. Keeping one model here
means a prompt change and a schema change cannot drift apart quietly.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
)

from hb_core.categories import DEFAULT_CATEGORY, Category, CategoryKind, get_category
from hb_core.money import parse_amount
from hb_core.time import DEFAULT_TIMEZONE, parse_datetime, tz, utcnow


def _coerce_amount(value: Any) -> Any:
    """Accept ``45000``, ``"45000"``, ``"Rp 45.000"`` and ``"45rb"``."""
    if isinstance(value, str):
        return parse_amount(value)
    if isinstance(value, float):  # models occasionally emit 45000.0
        return round(value)
    return value


def _coerce_datetime(value: Any) -> Any:
    if isinstance(value, str) and value.strip():
        text = value.strip()
        # A draft payload round-trips through JSONB, so an ISO string with an offset is the
        # common case here — parse it before falling back to the looser receipt formats.
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            pass
        try:
            return parse_datetime(text)
        except ValueError:
            return None
    return value


def _coerce_category(value: Any) -> Any:
    if isinstance(value, str):
        return get_category(value).slug
    return value


Amount = Annotated[int, BeforeValidator(_coerce_amount)]
MaybeDatetime = Annotated[datetime | None, BeforeValidator(_coerce_datetime)]
CategorySlug = Annotated[str, BeforeValidator(_coerce_category)]


class TransactionSource(StrEnum):
    PHOTO = "photo"
    TEXT = "text"
    MANUAL = "manual"


class TransactionStatus(StrEnum):
    CONFIRMED = "confirmed"
    VOID = "void"


class AccountKind(StrEnum):
    CASH = "cash"
    BANK = "bank"
    EWALLET = "ewallet"
    CREDIT = "credit"


class MemberRole(StrEnum):
    OWNER = "owner"
    MEMBER = "member"


class DraftStatus(StrEnum):
    PENDING = "pending"
    SAVED = "saved"
    DISCARDED = "discarded"


class ShoppingSessionStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class ExtractedItem(BaseModel):
    """One line on a receipt."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(max_length=120)
    qty: Decimal = Decimal(1)
    unit_amount: int | None = None
    total_amount: Amount = 0

    @field_validator("qty")
    @classmethod
    def _qty_positive(cls, value: Decimal) -> Decimal:
        return value if value > 0 else Decimal(1)


class ExtractedTransaction(BaseModel):
    """What the model must return, and what a draft stores.

    ``confidence`` is the model's own estimate and is *not* trusted on its own — the bot also
    cross-checks items against the total and can force the draft into edit mode.
    """

    model_config = ConfigDict(extra="ignore")

    amount: Amount
    currency: str = "IDR"
    occurred_at: MaybeDatetime = None
    merchant: str | None = Field(default=None, max_length=120)
    category_slug: CategorySlug = DEFAULT_CATEGORY
    kind: CategoryKind = CategoryKind.EXPENSE
    items: list[ExtractedItem] = Field(default_factory=list)
    note: str | None = Field(default=None, max_length=500)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)

    @field_validator("amount")
    @classmethod
    def _amount_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("amount must be greater than zero")
        return value

    @field_validator("currency")
    @classmethod
    def _currency_code(cls, value: str) -> str:
        code = value.strip().upper()
        if len(code) != 3 or not code.isalpha():
            raise ValueError(f"invalid currency: {value!r}")
        return code

    @field_validator("category_slug")
    @classmethod
    def _known_category(cls, value: str) -> str:
        return get_category(value).slug

    @field_validator("merchant", "note")
    @classmethod
    def _clean_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        return cleaned or None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def items_total(self) -> int:
        return sum(item.total_amount for item in self.items)

    @property
    def category(self) -> Category:
        return get_category(self.category_slug)

    def with_confidence_checks(self, *, tz_name: str = DEFAULT_TIMEZONE) -> ExtractedTransaction:
        """Apply the cheap, deterministic checks that catch the usual model mistakes.

        * items that do not add up to the stated total
        * a date in the future (a receipt cannot be from next month)
        * a suspiciously round total on a multi-line receipt (often a misread)

        Any problem lowers confidence, which is what pushes the draft into edit mode.
        """
        confidence = self.confidence
        if self.items and abs(self.items_total - self.amount) > 1:
            confidence = min(confidence, 0.45)

        if self.occurred_at is not None:
            local = self.occurred_at.astimezone(tz(tz_name))
            now_local = utcnow().astimezone(tz(tz_name))
            if local > now_local.replace(hour=23, minute=59):
                confidence = min(confidence, 0.4)

        if len(self.items) >= 3 and self.amount % 1000 == 0:
            confidence = min(confidence, 0.6)

        return self.model_copy(update={"confidence": round(confidence, 3)})

    @property
    def needs_review(self) -> bool:
        """Below this, the draft opens in edit mode instead of offering a one-tap save."""
        return self.confidence < 0.75 or (
            bool(self.items) and abs(self.items_total - self.amount) > 1
        )


class DraftPayload(BaseModel):
    """Everything a pending draft needs, stored as JSONB in ``drafts.payload``."""

    model_config = ConfigDict(extra="ignore")

    extracted: ExtractedTransaction
    source: TransactionSource = TransactionSource.MANUAL
    #: Telegram ``file_id`` of the receipt, when there was one.
    telegram_file_id: str | None = None
    #: Content hash of the receipt image, for duplicate detection.
    sha256: str | None = None
    #: ``provider:model`` that produced the extraction, for auditing.
    extracted_by: str | None = None
