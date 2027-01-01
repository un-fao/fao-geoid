"""`geoid migrate` as the Cloud Run job runs it: a subprocess whose environment
carries only the database URL and the public collection — no OIDC config.

GEOID_ENVIRONMENT=review is stricter than the job, which leaves it out: outside
development the app settings require OIDC, and migrations must not."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]


def test_migrate_needs_no_oidc_config_and_uses_the_configured_public_collection(_postgis):
    host, port = _postgis.get_container_host_ip(), _postgis.get_exposed_port(5432)
    server = f"geoid:geoid@{host}:{port}"
    with psycopg.connect(f"postgresql://{server}/geoid", autocommit=True) as admin:
        admin.execute("CREATE DATABASE migrate_as_the_job")
    # Strip all GEOID_* (conftest exports the OIDC env session-wide), then
    # provide what the Cloud Run migrate job mounts.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GEOID_")}
    env["GEOID_DATABASE_URL"] = f"postgresql+asyncpg://{server}/migrate_as_the_job"
    env["GEOID_PUBLIC_COLLECTION"] = "places"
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
    with psycopg.connect(f"postgresql://{server}/migrate_as_the_job") as db:
        [(slug, collection_id)] = db.execute("SELECT slug, id FROM collection").fetchall()
        [index] = db.execute(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_place_collection_external_id'"
        ).fetchone()
    assert slug == "places"
    # Ids are unique everywhere except in the configured collection.
    assert index.startswith("CREATE UNIQUE INDEX")
    assert f"WHERE (collection_id <> '{collection_id}'" in index
