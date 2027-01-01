"""Unit tests for the lifespan bootstrap's error tolerance — no DB.

A full database (SQLSTATE 53300) at cold start must not abort startup: the
instance starts, the request path answers 503 until slots free up, and the
idempotent bootstrap is retried in the background. Programming errors still propagate.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from asyncpg.exceptions import (
    AdminShutdownError,
    CannotConnectNowError,
    TooManyConnectionsError,
)
from fastapi import FastAPI
from sqlalchemy.exc import DBAPIError, ProgrammingError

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


@pytest.mark.parametrize(
    "exc",
    [
        TooManyConnectionsError("sorry, too many clients already"),
        CannotConnectNowError("the database system is starting up"),
        AdminShutdownError("terminating connection"),
        DBAPIError(
            "INSERT ...", {}, Exception("terminating\nconnection"), connection_invalidated=True
        ),
    ],
    ids=["full", "starting-up", "shutting-down", "lost-during-bootstrap"],
)
async def test_lifespan_starts_when_the_database_is_unavailable(monkeypatch, caplog, exc):
    _patch_lifespan_seams(monkeypatch, exc)
    caplog.set_level(logging.WARNING, logger="geoid")

    async with main.lifespan(FastAPI()):
        pass

    warnings = [r for r in caplog.records if r.name == "geoid" and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "bootstrap skipped" in message
    assert "INSERT" not in message and "\n" not in message


async def test_bootstrap_is_retried_after_the_database_went_silent(monkeypatch, caplog):
    is_done = asyncio.Event()
    attempts = 0

    async def _silent_once(session, settings):
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            is_done.set()
            return
        try:
            await asyncio.Event().wait()
        finally:  # the driver's rollback waits for an answer too
            await asyncio.Event().wait()

    _patch_lifespan_seams(monkeypatch, ValueError("replaced below"))
    monkeypatch.setattr(main, "ensure_public_collection", _silent_once)
    monkeypatch.setattr(main, "_BOOTSTRAP_WAIT_S", 0.01)
    monkeypatch.setattr(main, "DB_CAPACITY_RETRY_AFTER_S", 0)
    async with asyncio.timeout(5), main.lifespan(FastAPI()):
        await is_done.wait()
    assert "no answer from the database" in caplog.text


async def test_lifespan_stops_when_closing_the_connections_gets_no_answer(monkeypatch):
    async def _never_closes():
        await asyncio.Event().wait()

    _patch_lifespan_seams(monkeypatch, ConnectionRefusedError("refused"))
    monkeypatch.setattr(main, "dispose_engine", _never_closes)
    monkeypatch.setattr(main, "_SHUTDOWN_WAIT_S", 0.01)
    async with asyncio.timeout(5), main.lifespan(FastAPI()):
        pass


async def test_bootstrap_is_retried_until_it_succeeds(monkeypatch):
    outcomes = [ConnectionRefusedError("refused"), ValueError("unexpected"), None]
    is_done = asyncio.Event()

    async def _next_outcome(session, settings):
        if (outcome := outcomes.pop(0)) is not None:
            raise outcome
        is_done.set()

    _patch_lifespan_seams(monkeypatch, ValueError("replaced below"))
    monkeypatch.setattr(main, "ensure_public_collection", _next_outcome)
    monkeypatch.setattr(main, "DB_CAPACITY_RETRY_AFTER_S", 0)
    async with main.lifespan(FastAPI()), asyncio.timeout(5):
        await is_done.wait()
    assert outcomes == []


@pytest.mark.parametrize(
    "exc",
    [ValueError("bad settings"), ProgrammingError("INSERT ...", {}, Exception("no such table"))],
    ids=["settings", "schema"],
)
async def test_lifespan_propagates_programming_errors(monkeypatch, exc):
    _patch_lifespan_seams(monkeypatch, exc)

    with pytest.raises(type(exc)):
        async with main.lifespan(FastAPI()):
            pass
