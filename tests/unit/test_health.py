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


def _fake_sessionmaker(execute):
    def sessionmaker():
        return _FakeSession(execute)

    return sessionmaker


async def _request_health(monkeypatch, execute):
    from geoid.api import health
    from geoid.main import create_app

    monkeypatch.setattr(health, "get_sessionmaker", lambda: _fake_sessionmaker(execute))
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


async def test_health_db_down_returns_503(monkeypatch):
    async def execute(statement):
        raise OperationalError("SELECT 1", None, OSError("connection refused to localhost"))

    response = await _request_health(monkeypatch, execute)

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["db"] == "down"
    assert body["detail"] == "OperationalError"
    # The error class name only — never the message, which can embed host/user/DSN.
    assert "localhost" not in response.text
    # Unreachable DB: no expected recovery time to advertise.
    assert "Retry-After" not in response.headers


async def test_health_pool_timeout_returns_503(monkeypatch):
    async def execute(statement):
        raise SQLAlchemyTimeoutError("pool checkout timed out")

    response = await _request_health(monkeypatch, execute)

    assert response.status_code == 503
    body = response.json()
    assert body["db"] == "down"
    assert body["detail"] == "TimeoutError"
    assert response.headers["Retry-After"] == "5"


async def test_health_too_many_connections_returns_health_body_503(monkeypatch):
    async def execute(statement):
        raise TooManyConnectionsError(
            "remaining connection slots are reserved for roles with the SUPERUSER attribute"
        )

    response = await _request_health(monkeypatch, execute)

    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "db": "down",
        "version": __version__,
        "detail": "TooManyConnectionsError",
    }
    assert response.headers["Retry-After"] == "5"


@pytest.mark.parametrize(
    ("exc", "detail", "retry_after"),
    [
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
    ids=["starting-up", "shut-down-while-connecting", "shut-down-mid-probe"],
)
async def test_health_restarting_db_returns_health_body_503(monkeypatch, exc, detail, retry_after):
    async def execute(statement):
        raise exc

    response = await _request_health(monkeypatch, execute)

    assert response.status_code == 503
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
