"""Bulk-path timing gate for the v2 identity recipe (ADR-007 risk: the v2 hash is
plpgsql — never inlined, loops per vertex — and the schema layer adds a per-feature
Python degeneracy pre-check; both run up to GEOID_BULK_MAX_FEATURES times per
synchronous bulk request, 4000 at the deployed setting).

This is a smoke GATE, not a benchmark: the ceiling is deliberately generous (the
deployed request window is 600s on a faster machine than an emulated CI container)
so it only trips when the cost per feature or per request grows many times over,
never on ordinary machine noise. Its geometries are small, so it says nothing about
how the hash scales with vertices: ``test_identity_differential.py`` times that. The
measured duration is printed for the deploy-time record.
"""

from __future__ import annotations

import math
import time

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from geoid.config import Settings, get_settings
from geoid.repositories import place_repo

pytestmark = pytest.mark.integration

_DEPLOYED_BULK_MAX = 4000  # deploy.yml sets GEOID_BULK_MAX_FEATURES=4000
_CEILING_SECONDS = 180.0  # generous vs the deployed 600s window; prints actual


async def test_insert_hashes_each_geometry_once(session):
    await session.execute(text("SET LOCAL track_functions = 'all'"))
    collection_id = await session.scalar(text("SELECT id FROM collection WHERE slug = 'public'"))
    for expected_calls in (1, 2):  # first mint, then the idempotent repeat
        await place_repo.insert_place(
            session,
            collection_id=collection_id,
            geojson='{"type":"Point","coordinates":[12,40]}',
            external_id=None,
            provenance={},
            originating_instance="test-instance",
        )
        calls = await session.scalar(
            text(
                "SELECT pg_stat_get_xact_function_calls("
                "'geoid_geom_hash_default(geometry)'::regprocedure)"
            )
        )
        assert calls == expected_calls


def _distinct_square(i: int) -> dict:
    # Each square in its own lattice cells: 0.001 deg spacing >> the 1e-7 lattice.
    x = -170.0 + (i % 3000) * 0.001
    y = -80.0 + (i // 3000) * 0.001
    side = 0.0005
    return {
        "type": "Feature",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[x, y], [x + side, y], [x + side, y + side], [x, y + side], [x, y]]],
        },
        "properties": {},
    }


@pytest.fixture
async def deployed_scale_client(db_clean):
    """A client whose app allows the DEPLOYED bulk cap (code default is 1000)."""
    from geoid.main import create_app

    settings = Settings(_env_file=None, bulk_max_features=_DEPLOYED_BULK_MAX)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://testserver", timeout=_CEILING_SECONDS
    ) as http_client:
        yield http_client


def _closed_line(i: int) -> dict:
    # 25 vertices: 93% of production geometries have 25 or fewer. Closed is the
    # costly case, because it looks for the start vertex in both directions.
    x = -170.0 + (i % 3000) * 0.001
    y = -80.0 + (i // 3000) * 0.001
    ring = [
        [x + 4e-4 * math.cos(k * math.pi / 12), y + 4e-4 * math.sin(k * math.pi / 12)]
        for k in range(24)
    ]
    return {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": [*ring, ring[0]]},
        "properties": {},
    }


@pytest.mark.parametrize("make_feature", [_distinct_square, _closed_line])
async def test_max_size_bulk_request_fits_the_request_window(deployed_scale_client, make_feature):
    body = {
        "type": "FeatureCollection",
        "features": [make_feature(i) for i in range(_DEPLOYED_BULK_MAX)],
    }

    started = time.perf_counter()
    resp = await deployed_scale_client.post("/collections/public/items/bulk", json=body)
    elapsed = time.perf_counter() - started

    assert resp.status_code == 200
    summary = resp.json()["summary"]
    assert summary == {
        "received": _DEPLOYED_BULK_MAX,
        "accepted": _DEPLOYED_BULK_MAX,
        "rejected": 0,
    }
    print(
        f"\nbulk timing gate: {_DEPLOYED_BULK_MAX} features ({make_feature.__name__}) in {elapsed:.1f}s"
    )
    assert elapsed < _CEILING_SECONDS, (
        f"max-size bulk took {elapsed:.1f}s (> {_CEILING_SECONDS}s gate) — the v2 "
        "hash path may have regressed pathologically; profile before deploying"
    )
