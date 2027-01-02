"""PostgreSQL error introspection: SQLSTATEs and constraint names.

Not in ``api/errors.py``, so that ``registry_service`` need not import from ``api``.
"""

from __future__ import annotations

from asyncpg.exceptions import (
    AdminShutdownError,
    CannotConnectNowError,
    CrashShutdownError,
    PostgresConnectionError,
)
from sqlalchemy.exc import DBAPIError, IntegrityError, InterfaceError, OperationalError

from geoid.models import UQ_PLACE_EXTERNAL_ID

# PostgreSQL SQLSTATEs the write path discriminates on.
SQLSTATE_CHECK_VIOLATION = "23514"  # invalid / unsupported-type / empty geometry (DB CHECK)
SQLSTATE_CHARACTER_NOT_IN_REPERTOIRE = "22021"  # NUL byte in an input string (path or body)

# Raised by the v2 identity recipe (migration 0008) when a VALID geometry degenerates
# on the 1e-7 lattice. Deliberately NOT 23514: that path recovers the reason via
# ST_IsValidReason, which answers "Valid Geometry" here. Class GD is outside SQLSTATE
# class 23, so SQLAlchemy raises a generic DBAPIError, not an IntegrityError.
SQLSTATE_DEGENERATE_GEOMETRY = "GD001"

# geoid_quantize_v2's float8 -> bigint cast overflows (|c| >= ~9.2e11 degrees).
SQLSTATE_NUMERIC_OUT_OF_RANGE = "22003"

# ST_GeomFromGeoJSON parse failures: PostGIS lwgeom errors surface as XX000, bad
# parameters as 22023. Do not widen this set: any other sqlstate (e.g. 42883, a missing
# SQL function, the June-15 outage) is a server-side failure and must stay loud, never
# be mislabelled as the client's geometry.
GEOJSON_PARSE_SQLSTATES = frozenset({"XX000", "22023"})

# program_limit_exceeded: among others, a B-tree entry over about 2.7 kB.
SQLSTATE_PROGRAM_LIMIT_EXCEEDED = "54000"
# PostgreSQL cannot build an index entry over 8191 bytes. An id shorter than this is never
# the reason, because a stored value is compressed or kept as it is, never made longer.
_MIN_UNINDEXABLE_BYTES = 8_000


def sqlstate_of(exc: DBAPIError) -> str | None:
    """The SQLSTATE on a SQLAlchemy asyncpg error (``exc.orig.sqlstate``)."""
    return getattr(getattr(exc, "orig", None), "sqlstate", None)


def is_external_id_too_long(exc: DBAPIError, external_id: str | None) -> bool:
    """True if a place insert failed because ``external_id`` does not fit its index.

    PostgreSQL names the index in the error, but above 8 kB it fails earlier, while
    building the entry, and names nothing. The source routine identifies that failure in
    every server language, and the length rules out the index on the creator's subject.
    """
    if external_id is None or sqlstate_of(exc) != SQLSTATE_PROGRAM_LIMIT_EXCEEDED:
        return False
    driver_error = getattr(exc.orig, "__cause__", None)
    if getattr(driver_error, "constraint_name", None) == UQ_PLACE_EXTERNAL_ID:
        return True
    routine = getattr(driver_error, "server_source_function", None) or ""
    return (
        routine.startswith("index_form_tuple")
        and len(external_id.encode()) >= _MIN_UNINDEXABLE_BYTES
    )


def is_unencodable_text(exc: DBAPIError) -> bool:
    """True if the driver could not encode a string as UTF-8 (a lone surrogate)."""
    cause: BaseException | None = exc.orig
    while cause is not None:
        if isinstance(cause, UnicodeEncodeError):
            return True
        cause = cause.__cause__
    return False


def pg_fields(exc: IntegrityError) -> tuple[str | None, str | None]:
    """Extract ``(constraint_name, sqlstate)`` from a SQLAlchemy asyncpg IntegrityError.

    SQLAlchemy's asyncpg adapter exposes ``sqlstate`` on ``exc.orig`` but the
    ``constraint_name`` only on the wrapped asyncpg error at ``exc.orig.__cause__``.
    """
    orig = getattr(exc, "orig", None)
    cause = getattr(orig, "__cause__", None)
    constraint = getattr(cause, "constraint_name", None) or getattr(orig, "constraint_name", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(cause, "sqlstate", None)
    return constraint, sqlstate


# The server is shutting down or starting up, or it chose this transaction to end a
# deadlock. Nothing is wrong with the request, and the same request can succeed later.
_TRANSIENT_SQLSTATES = frozenset({"40P01", "57P01", "57P02", "57P03"})
# The same while connecting, where SQLAlchemy passes the driver's errors on unwrapped.
CONNECT_ERRORS = (
    CannotConnectNowError,
    AdminShutdownError,
    CrashShutdownError,
    PostgresConnectionError,
)


def is_transient(exc: DBAPIError) -> bool:
    """True if the statement failed only because of the database's momentary state."""
    sqlstate = sqlstate_of(exc) or ""
    return (
        exc.connection_invalidated
        or sqlstate in _TRANSIENT_SQLSTATES
        or sqlstate.startswith("08")  # lost while connecting, before SQLAlchemy can tell
    )


def is_db_unavailable(exc: DBAPIError) -> bool:
    """True if the database could not serve the statement, whatever the statement was."""
    return isinstance(exc, (OperationalError, InterfaceError)) or is_transient(exc)


def driver_message(exc: Exception) -> str:
    """The driver's own message on one line, without the SQL that ``str(exc)`` adds."""
    return " ".join(str(getattr(exc, "orig", None) or exc).split())
