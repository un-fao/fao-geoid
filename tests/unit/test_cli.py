"""Unit tests for the CLI dispatch + alembic.ini resolution."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import uvicorn

from geoid import cli

pytestmark = pytest.mark.unit


def test_alembic_ini_env_override(monkeypatch):
    monkeypatch.setenv("GEOID_ALEMBIC_INI", "/custom/alembic.ini")
    assert cli._alembic_ini() == "/custom/alembic.ini"


def test_alembic_ini_resolves_to_repo_file_from_any_folder(monkeypatch, tmp_path):
    monkeypatch.delenv("GEOID_ALEMBIC_INI", raising=False)
    monkeypatch.chdir(tmp_path)
    assert cli._alembic_ini() == str(Path(__file__).resolve().parents[2] / "alembic.ini")


@pytest.mark.parametrize(
    ("args", "target"), [(["web"], "run_web"), ([], "run_web"), (["migrate"], "run_migrate")]
)
def test_main_dispatches(monkeypatch, args, target):
    called = []
    monkeypatch.setattr(cli, target, lambda: called.append(target))
    monkeypatch.setattr(sys, "argv", ["geoid", *args])
    assert cli.main() == 0
    assert called == [target]


def test_main_unknown_command_returns_2(monkeypatch, caplog):
    monkeypatch.setattr(sys, "argv", ["geoid", "bogus"])
    with caplog.at_level("ERROR", logger="geoid.cli"):
        assert cli.main() == 2
    assert "unknown command" in caplog.text


@pytest.mark.parametrize(("value", "workers"), [(None, 1), ("1", 1), ("3", 3)])
def test_web_concurrency_sets_the_number_of_workers(monkeypatch, value, workers):
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    if value is not None:
        monkeypatch.setenv("WEB_CONCURRENCY", value)
    configs = []
    monkeypatch.setattr(uvicorn.Config, "configure_logging", lambda self: None)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: configs.append(uvicorn.Config(app, **kw)))
    cli.run_web()
    assert [config.workers for config in configs] == [workers]
