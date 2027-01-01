"""Input the database or JSON cannot carry answers a 422, never a 500."""

from __future__ import annotations

import json
import random
import string

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration

_JSON = {"Content-Type": "application/json"}


def _square(x: float, **extra: object) -> dict:
    ring = [[x, 0], [x + 1, 0], [x + 1, 1], [x, 1], [x, 0]]
    return {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]}, **extra}


def _fc(*features: dict) -> dict:
    return {"type": "FeatureCollection", "features": list(features)}


def _random_id(length: int) -> str:
    # Seeded and incompressible, so its index entry is as long as the id.
    return "".join(random.Random(length).choices(string.ascii_letters + string.digits, k=length))


async def _place_count(session) -> int:
    return await session.scalar(text("SELECT count(*) FROM place"))


@pytest.fixture
async def managed(client, admin_headers) -> str:
    resp = await client.post(
        "/manage/collections", headers=admin_headers, json={"id": "managed", "public_write": True}
    )
    assert resp.status_code == 201, resp.text
    return "/collections/managed/items"


# --- values JSON cannot carry ------------------------------------------------


@pytest.mark.parametrize(
    ("number", "echoed"), [("NaN", "nan"), ("1e400", "inf"), ("-Infinity", "-inf")]
)
async def test_non_finite_number_is_named_in_the_422(client, number, echoed):
    body = f'{{"type":"Feature","geometry":{{"type":"Point","coordinates":[{number},0]}}}}'
    resp = await client.post("/items", content=body, headers=_JSON)

    assert resp.status_code == 422, resp.text
    [error] = resp.json()["detail"]
    assert "coordinates must be finite numbers" in error["msg"]
    assert error["input"]["geometry"]["coordinates"] == [echoed, 0]


@pytest.mark.parametrize(("item", "echoed"), [("NaN", "nan"), (r'"\ud800"', r"\ud800")])
async def test_bulk_resolve_echoes_an_unprintable_geoid_escaped(client, item, echoed):
    resp = await client.post("/bulk_resolve", content=f'{{"geoids":[{item}]}}', headers=_JSON)

    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"][0]["input"] == echoed


async def test_surrogate_member_name_is_echoed_escaped(client):
    body = json.dumps(_square(0) | {"geometry": None, "\ud800": 1})
    resp = await client.post("/items", content=body, headers=_JSON)

    assert resp.status_code == 422, resp.text
    assert r"\ud800" in resp.json()["detail"][0]["input"]


async def test_body_that_is_not_text_is_echoed_escaped(client):
    headers = {"Content-Type": "application/octet-stream"}
    resp = await client.post("/bulk_resolve", content=b"\xff", headers=headers)

    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"][0]["input"] == r"\xff"


async def test_ordinary_422_body_keeps_fastapi_s_own_shape(client):
    resp = await client.post("/bulk_resolve", json={"geoids": ["zz"]})

    assert resp.status_code == 422
    [error] = resp.json()["detail"]
    assert set(error) == {"type", "loc", "msg", "input", "ctx"}
    assert error["input"] == "zz"


# --- ids that are not valid text ---------------------------------------------


@pytest.mark.parametrize("route", ["/items", "/items/bulk"])
async def test_surrogate_in_an_id_refuses_the_whole_request(client, session, route):
    bad = _square(10, id="a\ud800b")
    body = _fc(_square(0), bad) if route.endswith("bulk") else bad
    resp = await client.post(route, content=json.dumps(body), headers=_JSON)

    assert resp.status_code == 422, resp.text
    assert resp.json() == {"code": 422, "message": "invalid characters in input (not valid UTF-8)"}
    assert await _place_count(session) == 0


# --- ids longer than the external_id index can hold --------------------------


@pytest.mark.parametrize("length", [4_000, 16_000])
async def test_id_too_long_for_the_index_answers_422(client, session, managed, length):
    resp = await client.post(managed, json=_square(0, id=_random_id(length)))

    assert resp.status_code == 422, resp.text
    assert resp.json() == {"code": 422, "message": "external_id is too long for this collection"}
    assert await _place_count(session) == 0


@pytest.mark.parametrize("length", [4_000, 16_000])
async def test_bulk_rejects_only_the_row_whose_id_is_too_long(client, session, managed, length):
    long_id = _random_id(length)
    batch = _fc(_square(0, id="a"), _square(10, id=long_id), _square(20, id="c"))
    resp = await client.post(f"{managed}/bulk", json=batch)

    assert resp.status_code == 200, resp.text
    report = resp.json()
    assert [row["index"] for row in report["accepted"]] == [0, 2]
    assert report["rejected"] == [
        {
            "index": 1,
            "reason": "schema_invalid",
            "detail": "external_id is too long for this collection",
            "external_id": long_id,
        }
    ]
    assert await _place_count(session) == 2


async def test_long_id_is_stored_wherever_it_fits(client, session, managed):
    # The index holds the compressed id, and the public collection has no id index.
    compressible, incompressible = "x" * 16_000, _random_id(16_000)
    for url, feature in (
        (managed, _square(0, id=compressible)),
        ("/items", _square(10, id=incompressible)),
    ):
        resp = await client.post(url, json=feature)
        assert resp.status_code == 201, resp.text
        stored = await session.scalar(
            text("SELECT external_id FROM place WHERE id = :id"), {"id": resp.json()["geoid"]}
        )
        assert stored == resp.json()["external_id"] == feature["id"]


async def test_long_id_on_an_existing_shape_returns_its_geoid(client, managed):
    first = await client.post(managed, json=_square(0))
    again = await client.post(managed, json=_square(0, id=_random_id(16_000)))

    assert again.status_code == 201, again.text
    assert again.json()["geoid"] == first.json()["geoid"]


async def test_other_program_limits_stay_server_errors(client, session, managed):
    # Same SQLSTATE (54000) from another index: a server fault, whatever the id.
    await session.execute(
        text(
            "CREATE FUNCTION tmp_limit() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
            "RAISE EXCEPTION 'index row size 3000 exceeds btree version 4 maximum 2704 "
            "for index \"tmp_wide\"' USING ERRCODE = '54000'; END $$"
        )
    )
    await session.execute(
        text(
            "CREATE TRIGGER tmp_limit BEFORE INSERT ON place "
            "FOR EACH ROW EXECUTE FUNCTION tmp_limit()"
        )
    )
    await session.commit()
    try:
        with pytest.raises(DBAPIError, match="tmp_wide"):
            await client.post(managed, json=_square(0, id=_random_id(9_000)))
    finally:
        await session.execute(text("DROP TRIGGER tmp_limit ON place"))
        await session.execute(text("DROP FUNCTION tmp_limit()"))
        await session.commit()


async def test_oversized_creator_subject_is_not_blamed_on_the_id(
    client, managed, make_token, bearer
):
    # place_provenance_created_by_idx fails with the same unnamed error as a long id.
    headers = bearer(make_token(sub=_random_id(16_000)))
    with pytest.raises(DBAPIError, match="index row requires"):
        await client.post(managed, headers=headers, json=_square(0, id="a"))


# --- the bulk detail names the submitted type --------------------------------


@pytest.mark.parametrize(
    ("geometry", "detail"),
    [
        ({"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1]]]}, "geometry.Polygon."),
        ({"type": "LineString", "coordinates": [[0, 0]]}, "geometry.LineString."),
        ({"type": "Point", "coordinates": ["a", 0]}, "geometry.Point.coordinates"),
        (
            {"type": "MultiPolygon", "coordinates": [[[[0, 0], [1, "a"], [1, 1], [0, 0]]]]},
            "geometry.MultiPolygon.coordinates",
        ),
        (
            {"type": "GeometryCollection", "geometries": []},
            "geometry.type: unsupported geometry type",
        ),
        ({"coordinates": [0, 0]}, "geometry.Point.type: Field required"),
    ],
    ids=["polygon", "line", "point", "multipolygon", "collection", "no_type"],
)
async def test_bulk_detail_names_the_submitted_type(client, geometry, detail):
    batch = _fc(_square(0) | {"geometry": geometry}, _square(10))
    resp = await client.post("/items/bulk", content=json.dumps(batch), headers=_JSON)

    assert resp.status_code == 200, resp.text
    [rejected] = resp.json()["rejected"]
    assert rejected["reason"] == "schema_invalid"
    assert rejected["detail"].startswith(detail), rejected["detail"]
