"""Latitude-only coordinate bounds (ADR-012) through the live write path.

Two-layer enforcement, both pinned here, the same shape as the GD001 suite:

1. **Schema mirror** (``PlaceCreate``): latitude outside EPSG:4326's [-90, 90]
   answers a clean 422 on the single route and a ``schema_invalid`` reject on bulk.
   Longitude is cyclic and unbounded, so GAUL units whose vertices overshoot the
   antimeridian by float noise (Fiji) or ~0.6 m (Antarctica) now mint.
2. **DB authority** (``ck_place_geom_lat_in_crs_area``, migration 0014): writes
   that bypass the schema still cannot store a latitude outside the CRS area of
   use that ``postgis_srs`` reports, and the 23514 is reported as a latitude error.

Every accepted geometry is also checked for Python/SQL geoid parity, because the
golden vectors do not cover |lon| > 180.
"""

from __future__ import annotations

import pytest
from geojson_pydantic.geometries import Point
from sqlalchemy import select, text

from geoid.config import get_settings
from geoid.deps import Principal
from geoid.domain.geometry_identity import geoid_v2
from geoid.models import Collection
from geoid.schemas.place import PlaceCreate
from geoid.services import registry_service
from geoid.services.exceptions import GeometryInvalidError

pytestmark = pytest.mark.integration

_FIJI_LIKE = {
    "type": "Polygon",
    "coordinates": [
        [
            [179.5, -17],
            [180.0000000000001, -17],
            [180.0000000000001, -16],
            [179.5, -16],
            [179.5, -17],
        ]
    ],
}
_ANTARCTICA_LIKE = {
    "type": "Polygon",
    "coordinates": [
        [[-180.000005437, -85], [-179, -85], [-179, -80], [-180, -80], [-180.000005437, -85]]
    ],
}


def _feature(geometry: dict) -> dict:
    return {"type": "Feature", "geometry": geometry}


def _point(lon: float, lat: float) -> dict:
    return {"type": "Point", "coordinates": [lon, lat]}


def _constructed_point(lon: float, lat: float) -> PlaceCreate:
    """A feature built WITHOUT validation (model_construct), so it reaches the DB."""
    geometry = Point.model_construct(type="Point", coordinates=[lon, lat])
    return PlaceCreate.model_construct(type="Feature", geometry=geometry, properties={}, id=None)


async def _public_collection(session) -> Collection:
    return (
        await session.execute(select(Collection).where(Collection.slug == "public"))
    ).scalar_one()


# --- accepted: longitude past ±180 mints, with Python/SQL geoid parity --------


@pytest.mark.parametrize(
    "geometry",
    [_FIJI_LIKE, _ANTARCTICA_LIKE, _point(500, 10), _point(180, -90)],
    ids=["fiji_like", "antarctica_like", "lon_500", "corner"],
)
async def test_single_mint_accepts_longitude_past_180_with_python_sql_parity(client, geometry):
    resp = await client.post("/items", json=_feature(geometry))

    assert resp.status_code == 201, resp.text
    assert resp.json()["geoid"] == str(geoid_v2(geometry))


async def test_collection_extent_reports_longitude_past_180_as_stored(client, admin_headers):
    # Accepted consequence (ADR-012): the extent is the raw ST_Extent of the stored
    # geometry, so a longitude past 180 is reported as submitted, never clamped.
    await client.post("/collections/public/items", json=_feature(_point(500, 10)))

    desc = (await client.get("/collections/public", headers=admin_headers)).json()

    assert desc["extent"]["spatial"]["bbox"][0] == [500.0, 10.0, 500.0, 10.0]


# --- rejected by the schema mirror ---------------------------------------------


@pytest.mark.parametrize("lat", [90.0000000001, -90.0000000001])
async def test_single_post_with_latitude_past_90_answers_422(client, lat):
    resp = await client.post("/items", json=_feature(_point(0, lat)))

    assert resp.status_code == 422
    assert "latitude out of range" in resp.text


async def test_bulk_accepts_overshoot_and_rejects_a_swapped_pair(client):
    geometries = [_FIJI_LIKE, _ANTARCTICA_LIKE]
    features = [_feature(g) for g in [*geometries, _point(30, 120)]]

    resp = await client.post(
        "/items/bulk", json={"type": "FeatureCollection", "features": features}
    )

    assert resp.status_code == 200, resp.text
    report = resp.json()
    assert [row["geoid"] for row in report["accepted"]] == [str(geoid_v2(g)) for g in geometries]
    (rejected,) = report["rejected"]
    assert (rejected["index"], rejected["reason"]) == (2, "schema_invalid")
    assert "swapped pair" in rejected["detail"]


async def test_bulk_non_finite_coordinate_is_one_schema_invalid_reject(client):
    raw = (
        b'{"type":"FeatureCollection","features":['
        b'{"type":"Feature","geometry":{"type":"Point","coordinates":[10,10]}},'
        b'{"type":"Feature","geometry":{"type":"Point","coordinates":[NaN,0]}}]}'
    )

    resp = await client.post(
        "/items/bulk", content=raw, headers={"content-type": "application/json"}
    )

    assert resp.status_code == 200, resp.text
    report = resp.json()
    assert report["summary"] == {"received": 2, "accepted": 1, "rejected": 1}
    assert report["rejected"][0]["reason"] == "schema_invalid"


# --- DB authority: writes that bypass the schema ----------------------------------


async def test_function_reads_the_area_of_use_and_fails_closed_without_one(session):
    row = (
        await session.execute(
            text(
                "SELECT geoid_lat_within_area_of_use(ST_SetSRID(ST_MakePoint(500, 10), 4326)),"
                " geoid_lat_within_area_of_use(ST_SetSRID(ST_MakePoint(30, 120), 4326)),"
                " geoid_lat_within_area_of_use(ST_SetSRID(ST_MakePoint(0, 0), 999999))"
            )
        )
    ).one()

    assert tuple(row) == (True, False, False)


async def test_service_backstop_reports_the_latitude_not_valid_geometry(session):
    collection = await _public_collection(session)
    with pytest.raises(GeometryInvalidError, match="EPSG:4326 area of use.*swapped pair"):
        await registry_service.create_place(
            session,
            settings=get_settings(),
            principal=Principal.anonymous(),
            collection=collection,
            feature=_constructed_point(30, 120),
        )


async def test_bulk_service_backstop_rejects_the_latitude_row_not_the_batch(session):
    collection = await _public_collection(session)
    outcome = await registry_service._mint_one(
        session,
        settings=get_settings(),
        principal=Principal.anonymous(),
        collection=collection,
        index=0,
        feature=_constructed_point(30, 120),
    )

    assert outcome.reason == "invalid_geometry"
    assert "EPSG:4326 area of use" in outcome.detail


async def test_service_backstop_names_an_empty_geometry_before_the_latitude(session):
    # The recipe raises 23514 for an empty geometry too; with no latitude extent the
    # fail-closed function is false, so the helper must say "empty" first.
    collection = await _public_collection(session)
    empty = Point.model_construct(type="MultiPoint", coordinates=[])
    feature = PlaceCreate.model_construct(type="Feature", geometry=empty, properties={}, id=None)

    with pytest.raises(GeometryInvalidError, match="geometry is empty"):
        await registry_service.create_place(
            session,
            settings=get_settings(),
            principal=Principal.anonymous(),
            collection=collection,
            feature=feature,
        )


async def test_service_backstop_maps_22003_to_the_lattice_422(session):
    collection = await _public_collection(session)
    with pytest.raises(GeometryInvalidError, match="identity lattice"):
        await registry_service.create_place(
            session,
            settings=get_settings(),
            principal=Principal.anonymous(),
            collection=collection,
            feature=_constructed_point(1e12, 0),
        )
