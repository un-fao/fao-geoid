"""Unit tests for the global database-error handlers (no DB, no Docker).

A NUL byte in a request string (percent-00 path param, \\u0000 body member)
reaches Postgres and dies with SQLSTATE 22021 (character_not_in_repertoire) —
a client input problem, answered 422 at one global point. Every other
DBAPIError must re-raise so the loud-500 posture (traceback via
ServerErrorMiddleware) is preserved.
"""

from __future__ import annotations

import json
import logging

import pytest
from asyncpg.exceptions import (
    AdminShutdownError,
    CannotConnectNowError,
    ConnectionDoesNotExistError,
    DiskFullError,
    TooManyConnectionsError,
)
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from geoid.api.errors import register_exception_handlers

pytestmark = pytest.mark.unit


class _FakeDriverError(Exception):
    def __init__(self, sqlstate: str, message: str = "boom") -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


def _dbapi_error(sqlstate: str, message: str = "boom") -> DBAPIError:
    return DBAPIError("SELECT ...", {}, _FakeDriverError(sqlstate, message))


@pytest.fixture
def dbapi_handler():
    app = FastAPI()
    register_exception_handlers(app)
    return app.exception_handlers[DBAPIError]


async def test_nul_byte_sqlstate_maps_to_422(dbapi_handler):
    response = await dbapi_handler(None, _dbapi_error("22021"))
    assert response.status_code == 422
    body = json.loads(response.body)
    assert body == {"code": 422, "message": "invalid characters in input (NUL)"}


async def test_other_sqlstate_reraises_original_exception(dbapi_handler):
    exc = _dbapi_error("58030")
    with pytest.raises(DBAPIError) as exc_info:
        await dbapi_handler(None, exc)
    assert exc_info.value is exc


# --- Database capacity: slot exhaustion (53300) and pool checkout timeout -----
#
# asyncpg raises TooManyConnectionsError at connect time and SQLAlchemy does not
# wrap it, so the raw driver exception reaches the app. A pool checkout that
# waits past pool_timeout raises sqlalchemy.exc.TimeoutError, which is not a
# DBAPIError either. Both are transient capacity: 503 + Retry-After, one ERROR
# log line, and no driver or pool detail in the body.


def _app_raising(exc: Exception) -> FastAPI:
    async def _open_connection() -> None:
        raise exc

    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/probe", dependencies=[Depends(_open_connection)])
    @app.get("/grants/{email}", dependencies=[Depends(_open_connection)])
    async def _probe() -> dict:
        return {}

    return app


@pytest.mark.parametrize(
    ("exc", "log_marker"),
    [
        pytest.param(
            TooManyConnectionsError(
                "remaining connection slots are reserved for roles with the SUPERUSER attribute"
            ),
            "53300",
            id="too-many-connections",
        ),
        pytest.param(
            PoolTimeoutError(
                "QueuePool limit of size 5 overflow 15 reached, connection timed out, timeout 30.00"
            ),
            "pool exhausted",
            id="pool-checkout-timeout",
        ),
        pytest.param(
            CannotConnectNowError("the database system is starting up"),
            "CannotConnectNowError",
            id="starting-up",
        ),
        pytest.param(
            AdminShutdownError("terminating connection due to administrator command"),
            "AdminShutdownError",
            id="shut-down-while-connecting",
        ),
        pytest.param(
            ConnectionDoesNotExistError("connection was closed in the middle of operation"),
            "ConnectionDoesNotExistError",
            id="closed-while-connecting",
        ),
        pytest.param(
            ConnectionRefusedError(61, "Connect call failed ('db.internal', 5432)"),
            "ConnectionRefusedError",
            id="refused",
        ),
        pytest.param(
            _dbapi_error("40P01", "deadlock detected\nDETAIL: pids\nHINT: see log"),
            "40P01",
            id="deadlock",
        ),
        pytest.param(_dbapi_error("57P01"), "57P01", id="server-shutting-down"),
        pytest.param(_dbapi_error("08003"), "08003", id="lost-while-setting-up"),
        pytest.param(
            DBAPIError(
                "SELECT ...", {}, Exception("connection is closed"), connection_invalidated=True
            ),
            "connection is closed",
            id="connection-lost",
        ),
    ],
)
async def test_db_capacity_error_maps_to_503_with_retry_after(caplog, exc, log_marker):
    transport = ASGITransport(app=_app_raising(exc))

    with caplog.at_level(logging.ERROR, logger="geoid.api.errors"):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/probe")

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json() == {
        "code": 503,
        "message": "database temporarily unavailable; retry shortly",
    }
    for driver_text in ("SUPERUSER", "slots", "QueuePool", "overflow", "starting", "db.internal"):
        assert driver_text not in response.text
    records = [r for r in caplog.records if r.name == "geoid.api.errors"]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert log_marker in records[0].getMessage()
    assert "GET /probe" in records[0].getMessage()
    assert "SELECT" not in records[0].getMessage() and "\n" not in records[0].getMessage()
    assert records[0].exc_info is None


@pytest.mark.parametrize(
    "exc",
    [
        TooManyConnectionsError("full"),
        PoolTimeoutError("pool"),
        ConnectionRefusedError("refused"),
        _dbapi_error("57P01"),
    ],
    ids=["slots", "pool", "refused", "shut-down"],
)
async def test_db_failure_log_names_the_route_not_the_values_in_the_path(caplog, exc):
    transport = ASGITransport(app=_app_raising(exc))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/grants/eve@x.org")

    assert response.status_code == 503
    [record] = [r for r in caplog.records if r.name == "geoid.api.errors"]
    assert "GET /grants/{email}" in record.getMessage()
    assert "eve@x.org" not in record.getMessage()


@pytest.mark.parametrize(
    "exc",
    [DiskFullError("could not extend file"), FileNotFoundError("missing"), _dbapi_error("57014")],
    ids=["disk-full", "other-os-error", "statement-timeout"],
)
async def test_other_server_errors_still_500(exc):
    transport = ASGITransport(app=_app_raising(exc), raise_app_exceptions=False)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/probe")

    assert response.status_code == 500
