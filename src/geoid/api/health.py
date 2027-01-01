"""Health probe router — ``GET /health``: API liveness + DB connectivity.

Deliberately does NOT use the ``get_session`` dependency: that commits and
re-raises *outside* the handler body, so a dead DB would surface as an
unhandled 500 instead of the documented 503. The probe opens its own session,
mirroring the lifespan's tolerate-infra-errors pattern (``main.py``).
"""

from __future__ import annotations

import logging

from asyncpg.exceptions import CannotConnectNowError, TooManyConnectionsError
from fastapi import APIRouter, Response, status
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from geoid import __version__
from geoid.api.errors import DB_CAPACITY_RETRY_AFTER_S
from geoid.db import get_sessionmaker, give_up_after
from geoid.repositories._pg_errors import CONNECT_ERRORS, driver_message, is_db_unavailable
from geoid.schemas.health import HealthStatus

logger = logging.getLogger("geoid")

router = APIRouter(tags=["health"])

# Client-side bound on the whole probe: statement_timeout is server-side and
# only applies once connected — a black-holed host can hang TCP connect far
# longer than any probe period.
_PROBE_TIMEOUT_S = 5.0

# The infra-only set the lifespan tolerates, plus pool-checkout exhaustion.
# Builtin TimeoutError (raised by give_up_after) is an OSError subclass
# (3.10+), so the timeout guard is covered. Programming errors propagate as 500.
_DB_ERRORS = (
    DBAPIError,
    TooManyConnectionsError,
    *CONNECT_ERRORS,
    SQLAlchemyTimeoutError,
    OSError,
)
# Out of connections (server slots or the app's pool) or starting up: clears on its
# own, so advertise a retry. An unreachable DB has no such estimate.
_RETRY_ERRORS = (TooManyConnectionsError, SQLAlchemyTimeoutError, CannotConnectNowError)


async def _probe() -> None:
    async with get_sessionmaker()() as session:
        await session.execute(text("SELECT 1"))


@router.get(
    "/health",
    response_model=HealthStatus,
    summary="Health probe: API process + DB connectivity",
    responses={503: {"model": HealthStatus, "description": "Database unreachable."}},
)
async def health(response: Response) -> HealthStatus:
    try:
        await give_up_after(_PROBE_TIMEOUT_S, _probe())
    except _DB_ERRORS as exc:
        if isinstance(exc, DBAPIError) and not is_db_unavailable(exc):
            raise
        # Full message goes to the log only — asyncpg messages embed host/user.
        logger.warning("health: DB probe failed: %s", driver_message(exc))
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        if isinstance(exc, _RETRY_ERRORS):
            response.headers["Retry-After"] = str(DB_CAPACITY_RETRY_AFTER_S)
        return HealthStatus(
            status="unavailable", db="down", version=__version__, detail=type(exc).__name__
        )
    return HealthStatus(status="ok", db="up", version=__version__)
