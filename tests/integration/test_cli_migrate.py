"""`geoid migrate` as the Cloud Run job runs it: a subprocess whose environment
carries only the database URL — no OIDC config, GEOID_ENVIRONMENT=review."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]


def test_migrate_succeeds_without_oidc_config_in_review_environment(_migrated):
    # Strip all GEOID_* (conftest exports the OIDC env session-wide), then
    # provide exactly what the Cloud Run migrate job mounts.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GEOID_")}
    env["GEOID_DATABASE_URL"] = _migrated
    env["GEOID_ENVIRONMENT"] = "review"

    # cwd=ROOT: alembic.ini paths are cwd-relative. Caveat: a local .env with
    # OIDC config can mask the pre-fix red here; CI has no .env.
    result = subprocess.run(
        [sys.executable, "-m", "geoid.cli", "migrate"],
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_fresh_database_exempts_only_the_configured_public_collection(_migrated):
    """Reads migration 0012's index as migrated; ``db_clean`` builds its own copy."""
    import psycopg

    base = _migrated.replace("postgresql+asyncpg://", "postgresql://").rsplit("/", 1)[0]
    with psycopg.connect(f"{base}/postgres", autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS fresh_migrate")
        admin.execute("CREATE DATABASE fresh_migrate")
        try:
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GEOID_")}
            env["GEOID_DATABASE_URL"] = _migrated.rsplit("/", 1)[0] + "/fresh_migrate"
            env["GEOID_PUBLIC_COLLECTION"] = "open-data"
            result = subprocess.run(
                [sys.executable, "-m", "geoid.cli", "migrate"],
                env=env,
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=300,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            with psycopg.connect(f"{base}/fresh_migrate") as conn:
                collections = conn.execute("SELECT slug, id::text FROM collection").fetchall()
                index = conn.execute(
                    "SELECT indisunique, pg_get_indexdef(indexrelid, 1, true), "
                    "pg_get_indexdef(indexrelid, 2, true), pg_get_expr(indpred, indrelid) "
                    "FROM pg_index "
                    "WHERE indexrelid = 'uq_place_collection_external_id'::regclass"
                ).fetchone()
        finally:
            admin.execute("DROP DATABASE IF EXISTS fresh_migrate WITH (FORCE)")

    [(slug, public_id)] = collections
    assert slug == "open-data"
    predicate = f"(collection_id <> '{public_id}'::uuid)"
    assert index == (True, "collection_id", "external_id", predicate)
