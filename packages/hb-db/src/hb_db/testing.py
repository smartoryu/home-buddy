"""Test-only helpers for the database.

Why this exists: the test fixtures drop and recreate the schema. Pointing them at the development
database — which is what ``DATABASE_URL`` means — silently erases it every time someone runs
``uv run pytest``. So tests resolve a **separate** database (``<name>_test``), create it if it is
missing, and never touch the one the bot uses.
"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

from hb_db.base import DEFAULT_DATABASE_URL


def test_database_url(base: str | None = None) -> str:
    """``TEST_DATABASE_URL`` wins; otherwise derive ``<db>_test`` from ``DATABASE_URL``."""
    import os

    explicit = os.environ.get("TEST_DATABASE_URL", "").strip()
    if explicit:
        return explicit

    source = base or os.environ.get("DATABASE_URL") or DEFAULT_DATABASE_URL
    parts = urlsplit(source)
    name = parts.path.lstrip("/")
    if not name or name.endswith("_test"):
        return source
    return urlunsplit(parts._replace(path=f"/{name}_test"))


def ensure_database(url: str) -> None:
    """Create the database behind ``url`` when it does not exist yet. Idempotent."""
    import psycopg

    parts = urlsplit(url)
    name = parts.path.lstrip("/")
    admin = urlunsplit(parts._replace(path="/postgres"))
    # psycopg wants the plain scheme; SQLAlchemy's "+psycopg" suffix is not part of a libpq DSN.
    admin = admin.replace("postgresql+psycopg", "postgresql")
    if not name:
        return
    with (
        psycopg.connect(admin, autocommit=True, connect_timeout=5) as conn,
        conn.cursor() as cur,
    ):
        cur.execute("select 1 from pg_database where datname = %s", (name,))
        if cur.fetchone() is None:
            cur.execute(f'CREATE DATABASE "{name}"')
