"""Alembic environment — async (asyncpg) so production needs no extra driver.

The URL is read from GeoID settings (``GEOID_DATABASE_URL``), not from alembic.ini,
so the same migration run works in every deployment.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic import context
from alembic.runtime.migration import RevisionStep
from alembic.util import CommandError
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

# Import models so their tables register on Base.metadata (used for autogenerate).
import geoid.models  # noqa: F401  (side-effect import)
from geoid.config import DatabaseSettings
from geoid.db import Base

target_metadata = Base.metadata
# This migration looks the public collection up in the database.
_ONLINE_ONLY = "0012_public_external_id"


def _log_progress() -> None:
    """Name each migration on stderr; stdout carries the SQL of ``--sql``."""
    logger = logging.getLogger("alembic")
    logger.setLevel(logging.INFO)
    # Alembic gives its logger a NullHandler, so hasHandlers() is always true.
    if not logging.root.handlers and all(
        isinstance(handler, logging.NullHandler) for handler in logger.handlers
    ):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s [%(name)s] %(message)s"))
        logger.addHandler(handler)


def _settings() -> DatabaseSettings:
    # DatabaseSettings, not Settings: migrations must not require app-level
    # config (e.g. the OIDC issuer/JWKS URL) to reach the database.
    # Without a .env in the current folder the project's own one applies, so that the run
    # does not fall back to the default database. They are never mixed: each can describe
    # another deployment.
    project = Path(context.config.config_file_name or "alembic.ini").parent
    return DatabaseSettings(_env_file=".env" if Path(".env").exists() else project / ".env")


@contextmanager
def _public_collection_in_environment(name: str) -> Iterator[None]:
    """Migration 0012 reads only this variable, so a name set in a .env must reach it."""
    before = os.environ.get("GEOID_PUBLIC_COLLECTION")
    os.environ["GEOID_PUBLIC_COLLECTION"] = name
    try:
        yield
    finally:
        if before is None:
            del os.environ["GEOID_PUBLIC_COLLECTION"]
        else:
            os.environ["GEOID_PUBLIC_COLLECTION"] = before


def _refuse_online_only_upgrade() -> None:
    migration = context.get_context()
    if "destination_rev" not in migration.opts:
        return  # not a move between revisions
    steps = migration.opts["fn"](migration.get_current_heads(), migration)
    if any(
        isinstance(step, RevisionStep)
        and step.is_upgrade
        and step.revision.revision == _ONLINE_ONLY
        for step in steps
    ):
        raise CommandError(
            f"{_ONLINE_ONLY} reads the database, so --sql cannot include it. Upgrade past it with "
            f"`geoid migrate`, or write the SQL of later migrations only: "
            f"alembic upgrade {_ONLINE_ONLY}:head --sql"
        )


def run_migrations_offline(url: str) -> None:
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    _refuse_online_only_upgrade()
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def _run_async_migrations(url: str) -> None:
    connectable = create_async_engine(url, poolclass=pool.NullPool)
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


def run_migrations_online(url: str) -> None:
    asyncio.run(_run_async_migrations(url))


_log_progress()
_loaded = _settings()
with _public_collection_in_environment(_loaded.public_collection):
    if context.is_offline_mode():
        run_migrations_offline(_loaded.database_url)
    else:
        run_migrations_online(_loaded.database_url)
