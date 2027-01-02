"""Integration tests for the synchronous bulk mint route.

``POST /collections/{id}/items/bulk`` takes a GeoJSON FeatureCollection and mints
a geoid per feature, synchronously, with partial success: valid geometries are
inserted and bad ones are reported with the same reason a single POST returns.
A bad feature is one rejected row in a 200 report. The request as a whole fails only
when the batch, the collection or the caller is refused, or the server fails.
"""

from __future__ import annotations

from itertools import count
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from .feature_builders import square as _square

pytestmark = pytest.mark.integration

_BULK = "/collections/public/items/bulk"


def _fc(*features: dict) -> dict:
    return {"type": "FeatureCollection", "features": list(features)}


async def test_bulk_submitted_properties_are_accepted_but_never_persisted(client, session):
    # _mint_one parity with the single route: rich properties are accepted but the
    # stored provenance is exactly the geoid-prov/0.2 3-key contract.
    rich = {**_square(0, 0), "properties": {"_whisp": {"version": "2.1.0"}, "crop": "cocoa"}}
    resp = await client.post(_BULK, json=_fc(rich, _square(5, 5)))
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"] == {"received": 2, "accepted": 2, "rejected": 0}

    for accepted in body["accepted"]:
        stored = (
            await session.execute(
                text("SELECT provenance FROM place WHERE id = :id"), {"id": accepted["geoid"]}
            )
        ).scalar_one()
        assert stored == {
            "schema": "geoid-prov/0.2",
            "created_by": None,
            "originating_instance": "test-instance",
        }


async def test_bulk_external_id_conflict_against_existing(client, ext_collection):
    first = await client.post(
        f"/collections/{ext_collection}/items", json=_square(0, 0, external_id="ext1")
    )
    assert first.status_code == 201
    # Different geometry, same external_id already taken in the collection -> reject.
    resp = await client.post(
        f"/collections/{ext_collection}/items/bulk", json=_fc(_square(10, 10, external_id="ext1"))
    )
    body = resp.json()
    assert body["summary"] == {"received": 1, "accepted": 0, "rejected": 1}
    assert body["rejected"][0]["reason"] == "external_id_conflict"


async def test_bulk_invalid_geometry_rejected_batch_continues(client):
    # A self-intersecting polygon with NONZERO lattice area passes the PlaceCreate
    # schema (valid RFC 7946 structure; not lattice-degenerate, so the v2 pre-check
    # lets it through) but fails the ST_IsValid DB CHECK -> invalid_geometry, and
    # the surrounding valid features still mint. (A zero-area bowtie now rejects
    # earlier at the schema as identity-degenerate — test_identity_v2_degeneracy.)
    crossed = {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [4, 0], [0, 3], [3, 3], [0, 0]]]},
        "properties": {},
    }
    resp = await client.post(_BULK, json=_fc(_square(10, 10), crossed, _square(20, 20)))
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"] == {"received": 3, "accepted": 2, "rejected": 1}
    rejected = body["rejected"][0]
    assert rejected["index"] == 1
    assert rejected["reason"] == "invalid_geometry"
    assert rejected["detail"]  # carries ST_IsValidReason


async def test_bulk_schema_invalid_rejected_batch_continues(client):
    # A GeometryCollection fails the supported-geometry PlaceCreate schema -> one
    # schema_invalid row, never a 422 that sinks the whole request.
    collection = {
        "type": "Feature",
        "geometry": {
            "type": "GeometryCollection",
            "geometries": [{"type": "Point", "coordinates": [0, 0]}],
        },
        "properties": {},
    }
    resp = await client.post(_BULK, json=_fc(_square(10, 10), collection, _square(20, 20)))
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"] == {"received": 3, "accepted": 2, "rejected": 1}
    rejected = body["rejected"][0]
    assert rejected["index"] == 1
    assert rejected["reason"] == "schema_invalid"


async def test_bulk_mints_mixed_point_and_polygon(client):
    # Each geoid resolves to its own feature.
    point = {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [40, 40]},
        "properties": {},
    }
    multipoint = {
        "type": "Feature",
        "geometry": {"type": "MultiPoint", "coordinates": [[41, 41], [42, 42]]},
        "properties": {},
    }
    resp = await client.post(_BULK, json=_fc(point, multipoint, _square(50, 50)))
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"] == {"received": 3, "accepted": 3, "rejected": 0}
    types = []
    for accepted in body["accepted"]:
        feat = (await client.get(f"/{accepted['geoid']}")).json()
        assert feat["properties"]["geoid"] == accepted["geoid"]
        types.append(feat["geometry"]["type"])
    assert types == ["Point", "MultiPoint", "Polygon"]


async def test_bulk_mints_lines_and_dedups_a_reversed_one(client):
    line = [[0, 0], [2, 1], [5, 3]]
    features = [
        {"type": "Feature", "geometry": {"type": "LineString", "coordinates": line}},
        {"type": "Feature", "geometry": {"type": "LineString", "coordinates": line[::-1]}},
        {"type": "Feature", "geometry": {"type": "MultiLineString", "coordinates": [line]}},
        {"type": "Feature", "geometry": "LINESTRING (5 3, 2 1, 0 0)"},
    ]
    body = (await client.post(_BULK, json=_fc(*features))).json()
    assert body["summary"] == {"received": 4, "accepted": 4, "rejected": 0}
    single, reverse, multi, wkt = (a["geoid"] for a in body["accepted"])
    assert single == reverse == wkt != multi


async def test_bulk_rejects_undecodable_wkt_row_and_keeps_its_neighbours(client):
    bad = {"type": "Feature", "geometry": "MULTIPOINT (EMPTY, (2 3))", "properties": {}}
    resp = await client.post(_BULK, json=_fc(_square(60, 60), bad, _square(62, 62)))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["summary"] == {"received": 3, "accepted": 2, "rejected": 1}
    assert [a["index"] for a in body["accepted"]] == [0, 2]
    assert body["rejected"][0]["index"] == 1
    assert body["rejected"][0]["reason"] == "schema_invalid"


async def test_bulk_external_id_conflict_mid_batch_recovers(client, ext_collection):
    # [ext-X, ext-X dup, fresh]: the middle abort rolls back only its SAVEPOINT, so
    # the batch RECOVERS and the LATER feature still mints.
    resp = await client.post(
        f"/collections/{ext_collection}/items/bulk",
        json=_fc(
            _square(0, 0, external_id="ext-X"),
            _square(10, 10, external_id="ext-X"),
            _square(20, 20, external_id="fresh"),
        ),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"] == {"received": 3, "accepted": 2, "rejected": 1}
    rejected = body["rejected"][0]
    assert rejected["index"] == 1
    assert rejected["reason"] == "external_id_conflict"
    assert rejected["external_id"] == "ext-X"
    assert {a["index"] for a in body["accepted"]} == {0, 2}


@pytest.fixture
async def capped_client(client_for_settings):
    """A client whose app sees a tiny bulk cap (3), for exact-boundary tests."""
    async with client_for_settings(bulk_max_features=3) as http_client:
        yield http_client


@pytest.mark.parametrize("path", [_BULK, "/items/bulk"])
async def test_bulk_exactly_at_cap_succeeds_and_one_over_is_413(capped_client, path):
    at_cap = await capped_client.post(path, json=_fc(_square(0, 0), _square(5, 5), _square(10, 10)))
    assert at_cap.status_code == 200
    assert at_cap.json()["summary"]["accepted"] == 3

    over = await capped_client.post(path, json=_fc(*[_square(i * 2, 20) for i in range(4)]))
    assert over.status_code == 413
    assert over.json() == {
        "code": 413,
        "message": "bulk ingest rejected: 4 features exceeds the limit of 3 (GEOID_BULK_MAX_FEATURES)",
        "count": 4,
        "limit": 3,
    }


async def test_bulk_time_limit_keeps_finished_rows_and_resending_the_rest_adds_them(
    db_clean, session, monkeypatch
):
    from httpx import ASGITransport, AsyncClient

    from geoid.config import Settings, get_settings
    from geoid.main import create_app
    from geoid.services import registry_service

    # Every insert takes one second on this clock, so each request stops after one row.
    monkeypatch.setattr(registry_service, "time", SimpleNamespace(perf_counter=count().__next__))
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, bulk_time_limit_ms=1)
    left = [_square(0, 0), _square(5, 5), _square(10, 10)]
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as http_client:
        for stored in (1, 2, 3):
            resp = await http_client.post(_BULK, json=_fc(*left))
            assert resp.status_code == 200
            body = resp.json()
            assert [row["index"] for row in body["accepted"]] == [0]
            assert {row["reason"] for row in body["rejected"]} <= {"time_limit"}
            left = [left[row["index"]] for row in body["rejected"]]
            assert len(left) == 3 - stored
            total = await session.execute(text("SELECT count(*) FROM place"))
            assert total.scalar_one() == stored


async def test_bulk_empty_feature_collection_is_422(client):
    resp = await client.post(_BULK, json={"type": "FeatureCollection", "features": []})
    assert resp.status_code == 422


async def test_bulk_unknown_collection_404(client):
    resp = await client.post("/collections/ghost/items/bulk", json=_fc(_square(0, 0)))
    assert resp.status_code == 404
