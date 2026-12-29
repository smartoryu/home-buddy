"""hb-db: schema, sessions and repositories.

Everything that touches PostgreSQL goes through here — the bot never issues SQL itself.
"""

from hb_db.base import (
    DEFAULT_DATABASE_URL,
    create_all,
    create_engine,
    create_session_factory,
    database_url,
    drop_all,
    session_scope,
)
from hb_db.models import (
    ALL_TABLES,
    Account,
    Attachment,
    Budget,
    Category,
    Draft,
    Extraction,
    Household,
    HouseholdInvite,
    RecurringBill,
    ReportDelivery,
    ShoppingItem,
    ShoppingSession,
    Transaction,
    TransactionEdit,
    TransactionItem,
    User,
)

__version__ = "0.3.0"

__all__ = [
    "ALL_TABLES",
    "DEFAULT_DATABASE_URL",
    "Account",
    "Attachment",
    "Budget",
    "Category",
    "Draft",
    "Extraction",
    "Household",
    "HouseholdInvite",
    "RecurringBill",
    "ReportDelivery",
    "ShoppingItem",
    "ShoppingSession",
    "Transaction",
    "TransactionEdit",
    "TransactionItem",
    "User",
    "create_all",
    "create_engine",
    "create_session_factory",
    "database_url",
    "drop_all",
    "session_scope",
]
