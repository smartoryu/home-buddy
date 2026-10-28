#!/usr/bin/env python3
"""End-to-end smoke test against a throwaway database.

Runs the real code paths — migrations, seeds, household bootstrap, the text draft, saving,
aggregation, report rendering, CSV export and the report claim — without Telegram. That is
deliberate: the Telegram transport is aiogram's job (covered by unit tests with fakes), while
everything that could actually corrupt a ledger is ours and is exercised here.

    scripts/smoke.sh          # compose + this
    uv run python scripts/smoke.py

Exit code 0 means every step passed. A failing step prints the reason and stops.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
JAKARTA = ZoneInfo("Asia/Jakarta")
ADMIN_URL = os.environ.get(
    "SMOKE_ADMIN_URL", "postgresql://homebuddy:homebuddy@127.0.0.1:5433/homebuddy"
)
DB_NAME = f"homebuddy_smoke_{uuid.uuid4().hex[:8]}"

failures = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global failures
    print(f"{'PASS' if ok else 'FAIL'} {label}" + (f" — {detail}" if detail else ""))
    if not ok:
        failures += 1


def url_for(database: str, *, sqlalchemy: bool = False) -> str:
    """Rewrite only the *database* part of the DSN (never the user or password)."""
    parts = urlsplit(ADMIN_URL)
    scheme = "postgresql+psycopg" if sqlalchemy else parts.scheme
    return urlunsplit(parts._replace(scheme=scheme, path=f"/{database}"))


def psql_execute(sql: str, *, database: str = "postgres") -> None:
    import psycopg

    with (
        psycopg.connect(url_for(database), autocommit=True, connect_timeout=5) as conn,
        conn.cursor() as cur,
    ):
        cur.execute(sql)


def create_database() -> None:
    psql_execute(f'CREATE DATABASE "{DB_NAME}"')
    print(f"• created {DB_NAME}")


def drop_database() -> None:
    try:
        psql_execute(f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)')
        print(f"• dropped {DB_NAME}")
    except Exception as exc:
        print(f"! could not drop {DB_NAME}: {exc}")


def database_url() -> str:
    return url_for(DB_NAME, sqlalchemy=True)


def migrate() -> None:
    env = {**os.environ, "DATABASE_URL": database_url()}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "packages/hb-db/alembic.ini", "upgrade", "head"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    check("migrations", result.returncode == 0, result.stderr.strip().splitlines()[-1:] or "")
    if result.returncode != 0:
        raise SystemExit(1)


async def run_scenario() -> None:
    from finance_bot.services import ledger, reporting
    from finance_bot.services import text as text_service
    from hb_core import MonthPeriod
    from hb_db.base import create_engine, create_session_factory
    from hb_db.repositories import drafts as drafts_repo
    from hb_db.repositories import transactions as transactions_repo
    from hb_db.repositories.households import bootstrap_household, create_member, default_account

    engine = create_engine(database_url())
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            household, owner = await bootstrap_household(
                session,
                telegram_id=999000111,
                display_name="Ayu",
                username="ayu",
                household_name="Rumah Smoke",
            )
            guest = await create_member(
                session, household_id=household.id, telegram_id=999000222, display_name="Budi"
            )
            account = await default_account(session, owner)
            check("household", household.id is not None, f"{household.name}, 2 members")

            # 1. The fallback path — exactly what happens when no AI key is configured.
            draft = await text_service.draft_from_text(
                session,
                user=owner,
                household=household,
                chat_id=1,
                text="makan siang 45rb di sate taichan",
                ai_router=None,
                now=datetime(2026, 10, 12, 19, 30, tzinfo=JAKARTA),
            )
            payload = ledger.payload_of(draft.draft)
            check(
                "text draft (fallback)",
                payload.extracted.amount == 45_000 and payload.extracted_by == "fallback",
                f"Rp {payload.extracted.amount:,}".replace(",", "."),
            )

            view = await ledger.save_draft(
                session, draft=draft.draft, user=owner, household=household
            )
            check("save", view.amount_minor == 45_000, f"{view.category_name} · {view.member_name}")

            # 2. A second member records something, so the report has a split.
            second = await text_service.draft_from_text(
                session,
                user=guest,
                household=household,
                chat_id=2,
                text="bensin 100rb",
                ai_router=None,
                now=datetime(2026, 10, 14, 9, 0, tzinfo=JAKARTA),
            )
            await ledger.save_draft(session, draft=second.draft, user=guest, household=household)

            # 3. Aggregation, report and CSV.
            period = MonthPeriod(2026, 10)
            report = await reporting.build_report(session, household, period)
            check(
                "report total",
                report.summary.expense_minor == 145_000 and len(report.members) == 2,
                f"Rp {report.summary.expense_minor:,}".replace(",", "."),
            )
            check(
                "report text",
                "Rp 145.000" in reporting.render(report, household),
                "renders totals and categories",
            )

            csv_payload, filename, count = await reporting.export_bytes(session, household, period)
            header = csv_payload.decode("utf-8-sig").splitlines()[0]
            check(
                "csv export",
                count == 2 and csv_payload.startswith(b"\xef\xbb\xbf") and "amount" in header,
                filename,
            )

            url = reporting.chart_url(report, household, "https://quickchart.io/chart")
            check("chart url", bool(url and "quickchart" in url), "doughnut config encoded")

            # 4. The monthly claim is what makes the cron safe.
            first = await drafts_repo.claim_delivery(
                session, household_id=household.id, period=period
            )
            second_claim = await drafts_repo.claim_delivery(
                session, household_id=household.id, period=period
            )
            check("report claim is once-only", first and not second_claim)

            # 5. Void keeps the row but drops it from the totals.
            transaction = await transactions_repo.get_transaction(session, view.id, household.id)
            assert transaction is not None
            await transactions_repo.void_transaction(session, transaction, editor=owner)
            after = await transactions_repo.summary(session, household.id, period)
            check("void excluded from report", int(after.expense_minor) == 100_000)

            # 6. A date-led multi-line message becomes one transaction per line.
            from hb_core.batch import parse_dated_batch

            batch = parse_dated_batch(
                "26 Oktober\nBubur 16rb\nBensin 200rb\nRamen hakata 159rb",
                now=datetime(2026, 10, 27, 12, tzinfo=JAKARTA),
            )
            assert batch is not None
            batch_id, batch_drafts = await ledger.create_batch_drafts(
                session, user=owner, household=household, chat_id=3, batch=batch
            )
            saved, problems = await ledger.save_batch(
                session, drafts=batch_drafts, user=owner, household=household
            )
            check(
                "batch of 3 on one date",
                len(saved) == 3
                and not problems
                and {view.occurred_at.date().isoformat() for view in saved} == {"2026-10-26"},
                f"total Rp {sum(v.amount_minor for v in saved):,}".replace(",", "."),
            )

            final = await transactions_repo.summary(session, household.id, period)
            check(
                "batch included in the month",
                int(final.expense_minor) == 475_000 and int(final.count) == 4,
                f"Rp {int(final.expense_minor):,}".replace(",", "."),
            )
            _ = batch_id

            await session.rollback()
            _ = account
    finally:
        await engine.dispose()


def main() -> int:
    print("Home Buddy smoke test")
    try:
        create_database()
    except Exception as exc:
        print(f"FAIL could not connect to Postgres at {ADMIN_URL}: {exc}")
        print("     start it with: moon run compose:up")
        return 1

    try:
        os.environ["DATABASE_URL"] = database_url()
        migrate()
        asyncio.run(run_scenario())
    finally:
        drop_database()

    if failures:
        print(f"\n{failures} check(s) failed")
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
