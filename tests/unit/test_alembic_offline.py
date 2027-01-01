"""``alembic ... --sql`` writes SQL for a range, or refuses it before writing any."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


def _alembic(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    command = [sys.executable, "-m", "alembic", "-c", str(ROOT / "alembic.ini"), *args, "--sql"]
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("target", ["head", "0011_rename_writable_anon:head"])
def test_offline_upgrade_that_needs_the_database_is_refused_before_any_sql(tmp_path, target):
    result = _alembic("upgrade", target, cwd=tmp_path)

    assert result.returncode != 0
    assert "0012_public_external_id reads the database" in result.stderr + result.stdout
    assert ";" not in result.stdout.replace("FAILED:", "")


def test_offline_ensure_version_creates_the_table_once(tmp_path):
    result = _alembic("ensure_version", cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("CREATE TABLE alembic_version") == 1


@pytest.mark.parametrize(
    ("args", "sql"),
    [
        (("upgrade", "0012_public_external_id:head"), "UPDATE alembic_version"),
        (("upgrade", "0011_rename_writable_anon"), "CREATE TABLE place"),
        (("downgrade", "0012_public_external_id:0011_rename_writable_anon"), "DROP INDEX"),
        (("stamp", "0011_rename_writable_anon:head"), "UPDATE alembic_version"),
    ],
    ids=["later-only", "earlier-only", "downgrade", "stamp"],
)
def test_other_offline_ranges_write_plain_sql(tmp_path, args, sql):
    result = _alembic(*args, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert sql in result.stdout
    assert "INFO" not in result.stdout  # progress goes to stderr


def test_public_collection_from_an_env_file_does_not_stay_in_the_process(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GEOID_PUBLIC_COLLECTION", raising=False)
    (tmp_path / ".env").write_text("GEOID_PUBLIC_COLLECTION=places\n")
    command.upgrade(Config(ROOT / "alembic.ini"), "0012_public_external_id:head", sql=True)

    assert "GEOID_PUBLIC_COLLECTION" not in os.environ


@pytest.mark.parametrize("has_own_env", [False, True])
def test_project_env_file_applies_from_another_folder(tmp_path, has_own_env):
    project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    project.mkdir()
    elsewhere.mkdir()
    (project / "alembic.ini").write_text(
        f"[alembic]\nscript_location = {ROOT}/migrations\npath_separator = os\n"
    )
    # An unknown driver, so that the error names the URL in use without a database.
    (project / ".env").write_text("GEOID_DATABASE_URL=projectenv://db/x\n")
    if has_own_env:
        (elsewhere / ".env").write_text("GEOID_DATABASE_URL=folderenv://db/x\n")
        # Any setting that still came from this file would stop the run.
        (project / ".env").write_text("GEOID_PUBLIC_COLLECTION=not valid\n")
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GEOID_")}

    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(project / "alembic.ini"), "current"],
        cwd=elsewhere,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert ("folderenv" if has_own_env else "projectenv") in result.stderr
