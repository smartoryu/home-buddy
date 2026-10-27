"""Seed the database.

``python -m hb_db.seed``          categories only (safe to re-run)
``python -m hb_db.seed --demo``   additionally create a throwaway dev household

Idempotent by construction: categories are inserted with deterministic UUIDs and
``ON CONFLICT DO NOTHING``, so a re-run never duplicates or renames anything.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import select

from hb_core import DEFAULT_CURRENCY, DEFAULT_TIMEZONE
from hb_db.base import create_engine, create_session_factory, session_scope
from hb_db.models import Household
from hb_db.repositories.categories import ensure_global_categories
from hb_db.repositories.households import bootstrap_household

DEMO_TELEGRAM_ID = 100000001
DEMO_HOUSEHOLD = "Rumah Demo"


async def seed(*, demo: bool) -> int:
    engine = create_engine()
    factory = create_session_factory(engine)
    try:
        async with session_scope(factory) as session:
            created = await ensure_global_categories(session)
            print(f"categories: {created} inserted")

            if demo:
                existing = await session.execute(
                    select(Household).where(Household.name == DEMO_HOUSEHOLD)  # type: ignore[arg-type]
                )
                if existing.scalar_one_or_none() is None:
                    household, owner = await bootstrap_household(
                        session,
                        telegram_id=DEMO_TELEGRAM_ID,
                        display_name="Demo",
                        username="demo",
                        household_name=DEMO_HOUSEHOLD,
                        currency=DEFAULT_CURRENCY,
                        timezone=DEFAULT_TIMEZONE,
                    )
                    print(f"demo household: {household.id} (owner {owner.id})")
                else:
                    print("demo household: already present")
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed Home Buddy's categories.")
    parser.add_argument(
        "--demo", action="store_true", help="also create a demo household with an owner"
    )
    args = parser.parse_args(argv)
    return asyncio.run(seed(demo=args.demo))


if __name__ == "__main__":
    sys.exit(main())
