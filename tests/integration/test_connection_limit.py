"""Postgres refusing a connection (SQLSTATE 53300) answers 503 + Retry-After.

Reproduces connection-slot exhaustion through a real connect: a role with
``CONNECTION LIMIT 0`` gets "too many connections for role", the same SQLSTATE as
a server-wide ``max_connections`` overrun. The request runs the real ``POST /items``
route with a session dependency that mirrors ``geoid.db.get_session`` over an
engine logged in as that role.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = pytest.mark.integration

_ROLE = "geoid_no_slots"
_PASSWORD = "no-slots"  # noqa: S105 — throwaway role inside the test container


@pytest.fixture
async def no_slots_client(db_clean, _migrated):
    from geoid.db import get_session, get_sessionmaker
    from geoid.deps import get_jwks_client
    from geoid.main import create_app

    async with get_sessionmaker()() as admin:
        await admin.execute(
            text(f"CREATE ROLE {_ROLE} LOGIN PASSWORD '{_PASSWORD}' CONNECTION LIMIT 0")
        )
        await admin.commit()

    engine = create_async_engine(make_url(_migrated).set(username=_ROLE, password=_PASSWORD))
    sessionmaker = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    async def _no_slots_session():
        async with sessionmaker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app = create_app()
    app.dependency_overrides[get_session] = _no_slots_session
    app.dependency_overrides[get_jwks_client] = lambda: None  # anonymous write: no token to verify
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as http_client:
            yield http_client
    finally:
        await engine.dispose()
        async with get_sessionmaker()() as admin:
            await admin.execute(text(f"DROP ROLE {_ROLE}"))
            await admin.commit()


async def test_post_items_answers_503_when_postgres_refuses_the_connection(
    no_slots_client, unit_square_ccw
):
    response = await no_slots_client.post("/items", json=unit_square_ccw)

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json()["code"] == 503
    assert _ROLE not in response.text
