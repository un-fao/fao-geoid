"""Unit tests for the lifespan bootstrap's error tolerance — no DB.

A full database (SQLSTATE 53300) at cold start must not abort startup: the
instance starts, the request path answers 503 until slots free up, and the next
start re-runs the idempotent bootstrap. Programming errors still propagate.
"""

from __future__ import annotations

import logging

import pytest
from asyncpg.exceptions import TooManyConnectionsError
from fastapi import FastAPI

from geoid import main

pytestmark = pytest.mark.unit


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def commit(self):
        return None


async def _noop() -> None:
    return None


def _patch_lifespan_seams(monkeypatch, bootstrap_error: Exception) -> None:
    async def _raise(session, settings):
        raise bootstrap_error

    monkeypatch.setattr(main, "get_sessionmaker", lambda: _FakeSession)
    monkeypatch.setattr(main, "ensure_public_collection", _raise)
    monkeypatch.setattr(main, "_prefetch_jwks", _noop)
    monkeypatch.setattr(main, "dispose_engine", _noop)


async def test_lifespan_starts_when_postgres_refuses_the_connection(monkeypatch, caplog):
    _patch_lifespan_seams(
        monkeypatch,
        TooManyConnectionsError("sorry, too many clients already"),
    )
    caplog.set_level(logging.WARNING, logger="geoid")

    async with main.lifespan(FastAPI()):
        pass

    warnings = [r for r in caplog.records if r.name == "geoid" and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "bootstrap skipped" in warnings[0].getMessage()


async def test_lifespan_propagates_programming_errors(monkeypatch):
    _patch_lifespan_seams(monkeypatch, ValueError("bad settings"))

    with pytest.raises(ValueError, match="bad settings"):
        async with main.lifespan(FastAPI()):
            pass
