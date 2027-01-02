"""Unit tests for ``GET /health`` — DB connectivity probe, no Docker.

ASGITransport does not run the lifespan, so the default localhost DSN is never
dialed; the DB seam is ``geoid.api.health.get_sessionmaker`` (the module imports
the name directly, so patching ``geoid.db.get_sessionmaker`` would miss).
"""

from __future__ import annotations

import asyncio

import pytest
from asyncpg.exceptions import (
    AdminShutdownError,
    CannotConnectNowError,
    TooManyConnectionsError,
)
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from geoid import __version__

pytestmark = pytest.mark.unit


class _FakeSession:
    """Async-CM session whose ``execute`` is injected per test."""

    def __init__(self, execute):
        self._execute = execute

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def execute(self, statement):
        return await self._execute(statement)


async def _request_health(monkeypatch, execute):
    from geoid.api import health
    from geoid.main import create_app

    monkeypatch.setattr(health, "get_sessionmaker", lambda: lambda: _FakeSession(execute))
    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.get("/health")


async def test_health_ok_reports_db_up(monkeypatch):
    async def execute(statement):
        return None

    response = await _request_health(monkeypatch, execute)

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "db": "up",
        "version": __version__,
        "detail": None,
    }


@pytest.mark.parametrize(
    ("exc", "detail", "retry_after"),
    [
        (
            OperationalError("SELECT 1", None, OSError("connection refused to localhost")),
            "OperationalError",
            None,
        ),
        (SQLAlchemyTimeoutError("pool checkout timed out"), "TimeoutError", "5"),
        (
            TooManyConnectionsError("remaining connection slots are reserved"),
            "TooManyConnectionsError",
            "5",
        ),
        (
            CannotConnectNowError("the database system is starting up"),
            "CannotConnectNowError",
            "5",
        ),
        (AdminShutdownError("terminating connection"), "AdminShutdownError", None),
        (
            DBAPIError(
                "SELECT 1", None, Exception("terminating connection"), connection_invalidated=True
            ),
            "DBAPIError",
            None,
        ),
    ],
    ids=[
        "down",
        "pool-timeout",
        "too-many-connections",
        "starting-up",
        "shut-down-while-connecting",
        "shut-down-mid-probe",
    ],
)
async def test_health_db_error_returns_health_body_503(monkeypatch, exc, detail, retry_after):
    async def execute(statement):
        raise exc

    response = await _request_health(monkeypatch, execute)

    assert response.status_code == 503
    # The error class name only: its message can embed host, user or DSN.
    assert response.json() == {
        "status": "unavailable",
        "db": "down",
        "version": __version__,
        "detail": detail,
    }
    assert response.headers.get("Retry-After") == retry_after


async def test_health_does_not_hide_a_programming_error(monkeypatch):
    async def execute(statement):
        raise ProgrammingError("SELECT 1", None, Exception("syntax error"))

    with pytest.raises(ProgrammingError):
        await _request_health(monkeypatch, execute)


async def test_health_hung_db_returns_503(monkeypatch):
    from geoid.api import health

    monkeypatch.setattr(health, "_PROBE_TIMEOUT_S", 0.05)

    async def execute(statement):
        try:
            await asyncio.Event().wait()
        finally:  # the driver's rollback waits for an answer too
            await asyncio.Event().wait()

    async with asyncio.timeout(5):
        response = await _request_health(monkeypatch, execute)

    assert response.status_code == 503
    body = response.json()
    assert body["db"] == "down"
