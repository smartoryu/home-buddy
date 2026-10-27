"""Alembic environment.

``DATABASE_URL`` is the single source of truth (same DSN the bot uses). The engine is created
synchronously — psycopg 3 speaks both protocols through the same URL — which keeps migrations
readable and avoids the async-runner boilerplate for a task that runs once per deploy.
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool
from sqlmodel import SQLModel

from hb_db.base import DEFAULT_DATABASE_URL
from hb_db.models import ALL_TABLES  # noqa: F401  (import registers every table on the metadata)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

database_url = os.environ.get("DATABASE_URL") or DEFAULT_DATABASE_URL
# psycopg 3 speaks both protocols through the same DSN: the async engine the bot uses and the
# sync engine Alembic needs. Nothing to rewrite.
config.set_main_option("sqlalchemy.url", database_url)

target_metadata = SQLModel.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
            # Keep the version table out of autogenerate diffs.
            include_schemas=False,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
