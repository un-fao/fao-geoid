"""Async database engine, session factory, and the ORM declarative base.

A single async engine per process. Sessions are per-request and yielded by
:func:`get_session` (a FastAPI dependency). Models inherit :class:`Base`.
"""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterator, Coroutine
from typing import Any, TypeVar

from sqlalchemy import event
from sqlalchemy.engine.interfaces import DBAPIConnection, Dialect
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from geoid.config import Settings, get_settings


class Base(DeclarativeBase):
    """Declarative base for all GeoID ORM models."""


_T = TypeVar("_T")

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def _build_engine(settings: Settings) -> AsyncEngine:
    # Server-side timeouts cap how long any one statement runs and how long a
    # connection may sit idle inside a transaction — this bounds the blast radius
    # of a stalled request; the longest-lived transaction today is the synchronous
    # bulk POST, which holds one pooled connection for its whole batch.
    server_settings: dict[str, str] = {"application_name": f"geoid:{settings.instance_id}"}
    if settings.db_statement_timeout_ms:
        server_settings["statement_timeout"] = str(settings.db_statement_timeout_ms)
    if settings.db_idle_in_tx_timeout_ms:
        server_settings["idle_in_transaction_session_timeout"] = str(
            settings.db_idle_in_tx_timeout_ms
        )
    engine = create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        future=True,
        connect_args={"server_settings": server_settings},
    )
    event.listen(engine.sync_engine, "do_connect", _connect)
    return engine


def _connect(
    dialect: Dialect, _conn_rec: object, cargs: tuple[Any, ...], cparams: dict[str, Any]
) -> DBAPIConnection:
    """Open a connection, raising every network failure as a ``ConnectionError``.

    asyncio reports a host with several refusing addresses, a failed name lookup and a
    timeout as other kinds of OSError. Past this point they could not be told apart
    from other file and socket errors. A missing certificate file or a failed
    certificate check is a wrong setting, which a retry does not fix, so it stays as is.
    A missing Unix socket means that the server, or the proxy in front of it, is down.
    """
    try:
        return dialect.connect(*cargs, **cparams)
    except (ConnectionError, PermissionError, ssl.SSLError):
        raise
    except OSError as exc:
        is_unix_socket = str(cparams.get("host")).startswith("/")
        if isinstance(exc, FileNotFoundError) and not is_unix_socket:
            raise
        raise ConnectionError(f"{type(exc).__name__}: {exc}") from exc


# No lock needed: check-then-assign is synchronous (no `await` between the `is None`
# test and the assignment), so on the single event loop one coroutine can't preempt
# another mid-init; lifespan also warms these before the app serves.
def get_engine() -> AsyncEngine:
    """Lazily build (once) and return the process-wide async engine."""
    global _engine
    if _engine is None:
        _engine = _build_engine(get_settings())
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """Lazily build (once) and return the process-wide async session factory."""
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(
            bind=get_engine(),
            expire_on_commit=False,
            autoflush=False,
        )
    return _sessionmaker


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: yield a session, commit on success, roll back on error.

    Declare it as ``Depends(get_session, scope="function")``. The default request
    scope runs this teardown after the response is sent, so a failed commit would
    follow a 201 the client already received; function scope commits first. The
    read-only public resolvers (``GET /{geoid}``, ``POST /bulk_resolve``) keep the
    request scope, so their no-op commit stays off the response path.
    """
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            # Closing the session also rolls back, but when that rollback fails on an open
            # connection, close() alone would not give the connection back to the pool.
            await session.rollback()
            raise


async def give_up_after(seconds: float, work: Coroutine[Any, Any, _T]) -> _T:
    """Like ``asyncio.wait_for``, but it also ends when the connection has gone silent.

    The driver's own cleanup then waits for an answer as well, so one cancel is not enough.
    """
    task = asyncio.create_task(work)
    try:
        await asyncio.wait([task], timeout=seconds)
        if not task.done():
            raise TimeoutError(f"no answer from the database within {seconds:g} s")
        return task.result()
    finally:
        for _ in range(2):
            task.cancel()
            await asyncio.wait([task], timeout=0.5)


async def dispose_engine() -> None:
    """Dispose the engine on shutdown (releases the connection pool)."""
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _sessionmaker = None
