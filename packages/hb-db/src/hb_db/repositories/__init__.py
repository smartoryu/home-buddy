"""Repository surface.

Each module owns one aggregate:

* :mod:`hb_db.repositories.households` — households, members, invites, accounts
* :mod:`hb_db.repositories.categories` — the taxonomy and its seeds
* :mod:`hb_db.repositories.transactions` — the ledger, edits and aggregations
* :mod:`hb_db.repositories.drafts` — drafts, extraction audit, budgets, report claims

Views (``CategoryTotal``, ``ExportRow``, …) live in :mod:`hb_db.repositories.views`.
"""

from hb_db.repositories import bills, categories, drafts, households, shopping, transactions, views

__all__ = ["bills", "categories", "drafts", "households", "shopping", "transactions", "views"]
