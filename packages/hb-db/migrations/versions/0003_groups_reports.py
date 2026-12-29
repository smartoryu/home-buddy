"""groups, bills, shopping, and the dedupe key wide enough for every scheduled message

- households: the linked Telegram group and the daily-nudge switch
- recurring_bills and transactions.recurring_bill_id
- drafts.transaction_id (correct by replying) and a lookup index on (chat_id, message_id)
- shopping_sessions / shopping_items (one open session per household)
- report_deliveries.period widened from 7 to 64 characters, so weeks, years, nudges and bill
  reminders share the one idempotency table

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-29 14:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("households", sa.Column("group_chat_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "households",
        sa.Column("daily_nudge", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.create_unique_constraint("uq_households_group_chat_id", "households", ["group_chat_id"])

    op.create_table(
        "recurring_bills",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("household_id", sa.Uuid(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(length=80), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("day_of_month", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["category_id"], ["categories.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["household_id"], ["households.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("household_id", "name", name="uq_recurring_bills_household_name"),
    )
    op.create_index(
        "ix_recurring_bills_household", "recurring_bills", ["household_id"], unique=False
    )

    op.add_column("transactions", sa.Column("recurring_bill_id", sa.Uuid(), nullable=True))
    op.create_index(
        "ix_transactions_recurring_bill", "transactions", ["recurring_bill_id"], unique=False
    )
    op.create_foreign_key(
        "fk_transactions_recurring_bill_id",
        "transactions",
        "recurring_bills",
        ["recurring_bill_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column("drafts", sa.Column("transaction_id", sa.Uuid(), nullable=True))
    op.create_index("ix_drafts_chat_message", "drafts", ["chat_id", "message_id"], unique=False)
    op.create_foreign_key(
        "fk_drafts_transaction_id",
        "drafts",
        "transactions",
        ["transaction_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "shopping_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("household_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "open",
                "closed",
                "cancelled",
                name="shoppingsessionstatus",
                native_enum=False,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("opened_by", sa.Uuid(), nullable=True),
        sa.Column(
            "opened_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("store", sqlmodel.sql.sqltypes.AutoString(length=120), nullable=True),
        sa.Column("transaction_id", sa.Uuid(), nullable=True),
        sa.Column("chat_id", sa.BigInteger(), nullable=True),
        sa.Column("message_id", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["household_id"], ["households.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["opened_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["transaction_id"], ["transactions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_shopping_sessions_household", "shopping_sessions", ["household_id"], unique=False
    )
    # One open shopping list per household, enforced by the database.
    op.create_index(
        "uq_shopping_sessions_open",
        "shopping_sessions",
        ["household_id"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
    )

    op.create_table(
        "shopping_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(length=120), nullable=False),
        sa.Column("qty", sa.Numeric(precision=12, scale=3), nullable=False),
        sa.Column("unit_amount_minor", sa.BigInteger(), nullable=True),
        sa.Column("total_amount_minor", sa.BigInteger(), nullable=True),
        sa.Column("bought", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("added_by", sa.Uuid(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["added_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["session_id"], ["shopping_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_shopping_items_session", "shopping_items", ["session_id"], unique=False)

    op.alter_column(
        "report_deliveries",
        "period",
        existing_type=sa.VARCHAR(length=7),
        type_=sqlmodel.sql.sqltypes.AutoString(length=64),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "report_deliveries",
        "period",
        existing_type=sqlmodel.sql.sqltypes.AutoString(length=64),
        type_=sa.VARCHAR(length=7),
        existing_nullable=False,
    )
    op.drop_index("ix_shopping_items_session", table_name="shopping_items")
    op.drop_table("shopping_items")
    op.drop_index(
        "uq_shopping_sessions_open",
        table_name="shopping_sessions",
        postgresql_where=sa.text("status = 'open'"),
    )
    op.drop_index("ix_shopping_sessions_household", table_name="shopping_sessions")
    op.drop_table("shopping_sessions")
    op.drop_constraint("fk_drafts_transaction_id", "drafts", type_="foreignkey")
    op.drop_index("ix_drafts_chat_message", table_name="drafts")
    op.drop_column("drafts", "transaction_id")
    op.drop_constraint("fk_transactions_recurring_bill_id", "transactions", type_="foreignkey")
    op.drop_index("ix_transactions_recurring_bill", table_name="transactions")
    op.drop_column("transactions", "recurring_bill_id")
    op.drop_index("ix_recurring_bills_household", table_name="recurring_bills")
    op.drop_table("recurring_bills")
    op.drop_constraint("uq_households_group_chat_id", "households", type_="unique")
    op.drop_column("households", "daily_nudge")
    op.drop_column("households", "group_chat_id")
