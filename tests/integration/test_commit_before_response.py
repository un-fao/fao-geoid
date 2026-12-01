"""A write answers 201/200 only after its transaction has committed.

Runs against a real uvicorn server (``live_server``) to test what a socket client
receives: a commit that fails must surface as a 5xx, never as a success for a geoid
that was never stored.
"""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from geoid.domain.geometry_identity import geoid_v2

pytestmark = pytest.mark.integration


def _square(x: float) -> dict:
    return {
        "type": "Feature",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[x, 1], [x + 1, 1], [x + 1, 2], [x, 2], [x, 1]]],
        },
    }


@pytest.fixture
def http(live_server):
    # No keep-alive: after an unhandled 500 uvicorn closes the socket, and a reused
    # connection could fail the follow-up GET.
    limits = httpx.Limits(max_keepalive_connections=0)
    with httpx.Client(base_url=live_server, trust_env=False, timeout=30, limits=limits) as client:
        yield client


@pytest.fixture
def failing_commit(monkeypatch):
    """Make ``AsyncSession.commit`` raise; the list records each call."""
    calls = []

    async def _fail(self: AsyncSession) -> None:
        calls.append(self)
        raise RuntimeError("injected commit failure")

    monkeypatch.setattr(AsyncSession, "commit", _fail)
    return calls


def _status_of_geoid(http: httpx.Client, feature: dict) -> int:
    return http.get(f"/{geoid_v2(feature['geometry'])}").status_code


def test_single_write_answers_5xx_and_stores_nothing_when_commit_fails(
    http, failing_commit, monkeypatch
):
    feature = _square(101)

    resp = http.post("/items", json=feature)
    monkeypatch.undo()

    assert resp.status_code >= 500, resp.text
    assert len(failing_commit) == 1
    assert _status_of_geoid(http, feature) == 404


def test_bulk_write_answers_5xx_and_stores_nothing_when_commit_fails(
    http, failing_commit, monkeypatch
):
    features = [_square(105), _square(107)]

    resp = http.post("/items/bulk", json={"type": "FeatureCollection", "features": features})
    monkeypatch.undo()

    assert resp.status_code >= 500, resp.text
    assert len(failing_commit) == 1
    assert [_status_of_geoid(http, f) for f in features] == [404, 404]


def test_successful_write_is_resolvable_once_answered(http):
    feature = _square(109)

    resp = http.post("/items", json=feature)

    assert resp.status_code == 201, resp.text
    assert _status_of_geoid(http, feature) == 200
