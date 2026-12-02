"""Database capacity errors answer 503 + Retry-After through the real ``POST /items``.

Two ways to run out of connections, each behind a session dependency that mirrors
``geoid.db.get_session`` over a dedicated engine:

* Postgres refuses the connection (SQLSTATE 53300): a role with ``CONNECTION LIMIT 0``
  gets "too many connections for role", the same SQLSTATE as a server-wide
  ``max_connections`` overrun.
* The app's own pool is exhausted: a one-connection pool whose only connection is
  held, so checkout waits ``pool_timeout`` and raises ``sqlalchemy.exc.TimeoutError``.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = pytest.mark.integration

_ROLE = "geoid_no_slots"
_PASSWORD = "no-slots"  # noqa: S105 — throwaway role inside the test container


@asynccontextmanager
async def _client_over(engine):
    from geoid.db import get_session
    from geoid.deps import get_jwks_client
    from geoid.main import create_app

    sessionmaker = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    async def _session_over_engine():
        async with sessionmaker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app = create_app()
    app.dependency_overrides[get_session] = _session_over_engine
    app.dependency_overrides[get_jwks_client] = lambda: None  # anonymous write: no token to verify
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        yield client


@pytest.fixture
async def no_slots_client(db_clean, _migrated):
    from geoid.db import get_sessionmaker

    async with get_sessionmaker()() as admin:
        await admin.execute(
            text(f"CREATE ROLE {_ROLE} LOGIN PASSWORD '{_PASSWORD}' CONNECTION LIMIT 0")
        )
        await admin.commit()

    engine = create_async_engine(make_url(_migrated).set(username=_ROLE, password=_PASSWORD))
    try:
        async with _client_over(engine) as http_client:
            yield http_client
    finally:
        await engine.dispose()
        async with get_sessionmaker()() as admin:
            await admin.execute(text(f"DROP ROLE {_ROLE}"))
            await admin.commit()


@pytest.fixture
async def one_connection_engine(db_clean, _migrated):
    engine = create_async_engine(_migrated, pool_size=1, max_overflow=0, pool_timeout=1)
    try:
        yield engine
    finally:
        await engine.dispose()


async def test_post_items_answers_503_when_postgres_refuses_the_connection(
    no_slots_client, unit_square_ccw
):
    response = await no_slots_client.post("/items", json=unit_square_ccw)

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json()["code"] == 503
    assert _ROLE not in response.text


async def test_post_items_answers_503_when_the_connection_pool_is_exhausted(
    one_connection_engine, unit_square_ccw
):
    async with one_connection_engine.connect(), _client_over(one_connection_engine) as client:
        response = await client.post("/items", json=unit_square_ccw)

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json() == {
        "code": 503,
        "message": "database temporarily unavailable; retry shortly",
    }
