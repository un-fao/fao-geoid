"""A deadlock or a lost connection is the database's problem, and a retry fixes it: 503."""

from __future__ import annotations

import asyncio
import gc
from collections import Counter
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import InterfaceError

from geoid import main
from geoid.db import get_engine
from geoid.repositories import place_repo

pytestmark = pytest.mark.integration


def _square(x: float) -> dict:
    ring = [[x, 0], [x + 1, 0], [x + 1, 1], [x, 1], [x, 0]]
    return {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]}}


def _fc(*features: dict) -> dict:
    return {"type": "FeatureCollection", "features": list(features)}


def _assert_retry_later(response) -> None:
    assert response.status_code == 503, response.text
    assert response.headers["Retry-After"] == "5"
    assert response.json() == {
        "code": 503,
        "message": "database temporarily unavailable; retry shortly",
    }


async def test_deadlocked_batch_answers_503_and_a_resend_completes_it(client, session, monkeypatch):
    # Each batch stores a shape of its own and one shared shape, then waits for the other
    # batch to do the same. Each third shape is then locked by the other batch: a certain
    # deadlock.
    insert_place = place_repo.insert_place
    both_hold_a_shared_shape = asyncio.Barrier(2)
    calls: Counter[asyncio.Task | None] = Counter()

    async def insert_then_wait(*args, **kwargs):
        batch = asyncio.current_task()
        calls[batch] += 1
        result = await insert_place(*args, **kwargs)
        if calls[batch] == 2:
            await both_hold_a_shared_shape.wait()
        return result

    batches = [
        _fc(_square(20), _square(0), _square(10)),
        _fc(_square(30), _square(10), _square(0)),
    ]
    with monkeypatch.context() as overlap:
        overlap.setattr(place_repo, "insert_place", insert_then_wait)
        async with asyncio.timeout(20):
            answers = await asyncio.gather(*(client.post("/items/bulk", json=b) for b in batches))

    assert sorted(a.status_code for a in answers) == [200, 503]
    lost = next(i for i, a in enumerate(answers) if a.status_code == 503)
    _assert_retry_later(answers[lost])
    won = answers[1 - lost].json()
    complete = {"received": 3, "accepted": 3, "rejected": 0}
    assert won["summary"] == complete
    stored = await session.scalars(text("SELECT id::text FROM place"))
    assert set(stored) == {row["geoid"] for row in won["accepted"]}

    resent = await client.post("/items/bulk", json=batches[lost])
    assert resent.status_code == 200
    assert resent.json()["summary"] == complete
    accepted = {row["geoid"] for r in (won, resent.json()) for row in r["accepted"]}
    stored = await session.scalars(text("SELECT id::text FROM place"))
    assert len(accepted) == 4
    assert set(stored) == accepted


@pytest.mark.parametrize("route", ["/items", "/items/bulk"])
async def test_connection_cut_during_an_upload_answers_503_and_stores_nothing(
    client, session, monkeypatch, route
):
    insert_place = place_repo.insert_place

    async def insert_then_cut(request_session, **kwargs):
        result = await insert_place(request_session, **kwargs)
        pid = await request_session.scalar(text("SELECT pg_backend_pid()"))
        await session.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
        await request_session.execute(text("SELECT 1"))
        return result

    body = _square(0) if route == "/items" else _fc(_square(0))
    with monkeypatch.context() as cut:
        cut.setattr(place_repo, "insert_place", insert_then_cut)
        _assert_retry_later(await client.post(route, json=body))

    assert await session.scalar(text("SELECT count(*) FROM place")) == 0
    assert (await client.post(route, json=body)).status_code in (200, 201)


async def test_failed_rollback_gives_the_connection_back(client, monkeypatch):
    engine = get_engine()
    dialect = engine.sync_engine.dialect
    attempts = 0

    def refuse(connection):
        nonlocal attempts
        attempts += 1
        raise dialect.dbapi.InterfaceError("another operation is in progress")

    gc.disable()  # it would hide a connection that is never returned
    try:
        with monkeypatch.context() as broken:
            broken.setattr(dialect, "do_rollback", refuse)
            with pytest.raises(InterfaceError):
                await client.get("/collections/missing/external/x")
        assert attempts
        assert engine.pool.checkedout() == 0
    finally:
        gc.enable()
    assert (await client.post("/items", json=_square(0))).status_code == 201


async def test_public_collection_is_created_once_a_lost_database_is_back(
    client, session, monkeypatch
):
    await session.execute(text("DELETE FROM collection"))
    await session.commit()
    ensure = main.ensure_public_collection
    attempts = 0
    is_first_answer_checked = asyncio.Event()

    async def ensure_then_cut_once(request_session, settings):
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            await is_first_answer_checked.wait()
        await ensure(request_session, settings)
        if attempts == 1:
            pid = await request_session.scalar(text("SELECT pg_backend_pid()"))
            await session.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})

    monkeypatch.setattr(main, "ensure_public_collection", ensure_then_cut_once)
    monkeypatch.setattr(main, "DB_CAPACITY_RETRY_AFTER_S", 0.01)
    monkeypatch.setattr(main, "_prefetch_jwks", AsyncMock())
    async with main.lifespan(main.app), asyncio.timeout(20):
        assert (await client.post("/items", json=_square(0))).status_code == 404
        is_first_answer_checked.set()
        while (await client.post("/items", json=_square(0))).status_code != 201:
            await asyncio.sleep(0.05)
    assert attempts == 2
