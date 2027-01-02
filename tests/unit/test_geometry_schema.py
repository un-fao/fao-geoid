"""Unit tests for ingest validation (RFC 7946 + lon/lat bounds + supported types).

Supported geometry types: Point, LineString, Polygon and their Multi forms.
GeometryCollection is rejected at the schema boundary (422).
"""

from __future__ import annotations

from typing import get_args

import pytest
from geojson_pydantic.geometries import Polygon
from pydantic import TypeAdapter, ValidationError

from geoid.schemas.place import (
    _GEOMETRY_MODELS,
    PlaceCreate,
    SupportedGeometry,
    _validate_named_type_first,
    geometry_to_geojson,
    iter_positions,
)

pytestmark = pytest.mark.unit


def _wkt_feature(wkt: str, **extra) -> dict:
    return {"type": "Feature", "geometry": wkt, "properties": {}, **extra}


_VALID_POLYGON = {
    "type": "Feature",
    "geometry": {
        "type": "Polygon",
        "coordinates": [[[10, 10], [11, 10], [11, 11], [10, 11], [10, 10]]],
    },
    "properties": {},
}


def test_iter_positions_walks_polygon():
    positions = list(iter_positions([[[0, 0], [1, 0], [1, 1], [0, 0]]]))
    assert positions == [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0)]


def test_iter_positions_walks_multipolygon():
    mp = [[[[0, 0], [1, 0], [1, 1], [0, 0]]], [[[5, 5], [6, 5], [6, 6], [5, 5]]]]
    positions = list(iter_positions(mp))
    assert (5.0, 5.0) in positions and (1.0, 1.0) in positions
    assert len(positions) == 8


def test_iter_positions_walks_point():
    assert list(iter_positions([3.0, 4.0])) == [(3.0, 4.0)]


def test_iter_positions_walks_multipoint():
    assert list(iter_positions([[0, 0], [5, 5]])) == [(0.0, 0.0), (5.0, 5.0)]


def test_accepts_valid_polygon_and_extracts_external_id_from_feature_id():
    feature = PlaceCreate.model_validate({**_VALID_POLYGON, "id": "plot-1"})
    assert feature.geometry.type == "Polygon"
    assert feature.external_id == "plot-1"


def test_external_id_is_none_when_feature_has_no_id():
    feature = PlaceCreate.model_validate(_VALID_POLYGON)
    assert feature.external_id is None


def test_feature_without_properties_is_accepted():
    # Deliberate RFC 7946 input leniency: an omitted properties member parses as null.
    feature = PlaceCreate.model_validate(
        {"type": "Feature", "geometry": _VALID_POLYGON["geometry"]}
    )
    assert feature.properties is None


def test_accepts_multipolygon():
    feature = PlaceCreate.model_validate(
        {
            "type": "Feature",
            "geometry": {
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            "properties": {},
        }
    )
    assert feature.geometry.type == "MultiPolygon"


def test_accepts_point_geometry():
    feature = PlaceCreate.model_validate(
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [0, 0]},
            "properties": {},
        }
    )
    assert feature.geometry.type == "Point"


def test_accepts_multipoint():
    feature = PlaceCreate.model_validate(
        {
            "type": "Feature",
            "geometry": {"type": "MultiPoint", "coordinates": [[0, 0], [5, 5]]},
            "properties": {},
        }
    )
    assert feature.geometry.type == "MultiPoint"


@pytest.mark.parametrize(
    "geometry",
    [
        {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
        {"type": "LineString", "coordinates": [[0, 0], [2, 2], [2, 0], [0, 2]]},  # crosses itself
        {"type": "MultiLineString", "coordinates": [[[0, 0], [1, 1]], [[5, 5], [6, 6]]]},
    ],
)
def test_accepts_lines(geometry):
    feature = PlaceCreate.model_validate({"type": "Feature", "geometry": geometry})
    assert feature.geometry.type == geometry["type"]


@pytest.mark.parametrize(
    "geometry",
    [
        {"type": "LineString", "coordinates": []},
        {"type": "LineString", "coordinates": [[0, 0]]},
        {"type": "LineString", "coordinates": [[0, 0], [1e-8, 0]]},  # one lattice point
        {"type": "LineString", "coordinates": [[0, 0, 1], [1, 1, 1]]},
        {"type": "LineString", "coordinates": [[0, 0], [0, 91]]},
        {"type": "MultiLineString", "coordinates": []},
        {"type": "MultiLineString", "coordinates": [[[0, 0], [1, 1]], []]},
        {"type": "MultiLineString", "coordinates": [[[0, 0], [1, 1]], [[5, 5], [5, 5]]]},
    ],
    ids=[
        "empty",
        "one_position",
        "degenerate",
        "z",
        "latitude",
        "multi_empty",
        "empty_member",
        "degenerate_member",
    ],
)
def test_rejects_unusable_lines(geometry):
    with pytest.raises(ValidationError):
        PlaceCreate.model_validate({"type": "Feature", "geometry": geometry})


def test_rejects_empty_multipoint():
    # RFC 7946 sets no minimum for MultiPoint and geojson-pydantic accepts an empty one;
    # PlaceCreate's own validator rejects it.
    with pytest.raises(ValidationError, match="geometry is empty"):
        PlaceCreate.model_validate(
            {
                "type": "Feature",
                "geometry": {"type": "MultiPoint", "coordinates": []},
                "properties": {},
            }
        )


def test_rejects_multipolygon_whose_polygon_has_no_rings():
    with pytest.raises(ValidationError, match="polygon has no rings"):
        PlaceCreate.model_validate(
            {"type": "Feature", "geometry": {"type": "MultiPolygon", "coordinates": [[]]}}
        )


def test_valid_geometry_is_validated_only_as_the_type_it_names():
    def validate_union(geometry):
        pytest.fail("the whole union was validated")

    geometry = _validate_named_type_first(_VALID_POLYGON["geometry"], validate_union)
    assert geometry.type == "Polygon"


def test_a_feature_uses_the_validation_by_named_type(monkeypatch):
    validated = []

    class _Recorder:
        @staticmethod
        def model_validate(geometry):
            validated.append(geometry)
            return Polygon.model_validate(geometry)

    monkeypatch.setitem(_GEOMETRY_MODELS, "Polygon", _Recorder)
    PlaceCreate.model_validate(_VALID_POLYGON)
    assert validated == [_VALID_POLYGON["geometry"]]


@pytest.mark.parametrize("name", ["Polygon", "Circle", ["Polygon"], None])
def test_rejected_geometry_reports_the_errors_of_the_whole_union(name):
    def errors(validate, value):
        with pytest.raises(ValidationError) as caught:
            validate(value)
        return caught.value.errors(include_url=False, include_context=False)

    unclosed = {"type": name, "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1]]]}
    union = TypeAdapter(get_args(SupportedGeometry)[0])
    expected = [
        {**error, "loc": ("geometry", *error["loc"])}
        for error in errors(union.validate_python, unclosed)
    ]
    assert len(expected) > 5
    assert errors(PlaceCreate.model_validate, {"type": "Feature", "geometry": unclosed}) == expected


def _point(lon: float, lat: float) -> dict:
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}}


def _square(lon: float, lat: float, size: float = 1.0) -> dict:
    ring = [[lon, lat], [lon + size, lat], [lon + size, lat + size], [lon, lat + size], [lon, lat]]
    return {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]}}


# --- Coordinate rule (ADR-012): latitude in [-90, 90], longitude unbounded ----


def test_accepts_longitude_beyond_180_because_longitude_is_cyclic():
    PlaceCreate.model_validate(_point(200, 0))
    PlaceCreate.model_validate(_point(500, 10))


@pytest.mark.parametrize(
    "ring",
    [
        # Fiji-like: float noise just east of the antimeridian (GAUL 3995).
        [
            [179.5, -17],
            [180.0000000000001, -17],
            [180.0000000000001, -16],
            [179.5, -16],
            [179.5, -17],
        ],
        # Antarctica-like: a vertex ~0.6 m west of -180 (GAUL 4108).
        [[-180.000005437, -85], [-179, -85], [-179, -80], [-180, -80], [-180.000005437, -85]],
    ],
    ids=["fiji_like", "antarctica_like"],
)
def test_accepts_gaul_antimeridian_overshoot_polygons(ring):
    PlaceCreate.model_validate(
        {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]}}
    )


def test_accepts_the_inclusive_latitude_extremes():
    PlaceCreate.model_validate(_point(180, -90))
    PlaceCreate.model_validate(_point(-180, 90))


@pytest.mark.parametrize("lat", [90.0000000001, -90.0000000001, 120.0])
def test_rejects_latitude_outside_the_epsg4326_area_of_use(lat):
    with pytest.raises(ValidationError, match="latitude out of range.*swapped pair"):
        PlaceCreate.model_validate(_point(30, lat))


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("axis", ["lon", "lat"])
def test_rejects_non_finite_coordinates(value, axis):
    lon, lat = (value, 0.0) if axis == "lon" else (0.0, value)
    with pytest.raises(ValidationError, match="finite numbers"):
        PlaceCreate.model_validate(_point(lon, lat))


@pytest.mark.parametrize("lon", [1e12, -1e12, 1e305])
def test_rejects_longitude_past_the_identity_lattice_limit_with_a_422_message(lon):
    # Past |lon| ~ 9.2e11 the int64 lattice index overflows; 1e305 * 1e7 is inf. Both
    # must be a ValidationError (a 422), never struct.error or OverflowError (a 500).
    with pytest.raises(ValidationError, match="identity lattice"):
        PlaceCreate.model_validate(_point(lon, 0))


def test_accepts_longitude_just_inside_the_identity_lattice_limit():
    PlaceCreate.model_validate(_point(9.2e11, 0))


def test_rejects_multipoint_out_of_bounds():
    with pytest.raises(ValidationError):
        PlaceCreate.model_validate(
            {
                "type": "Feature",
                "geometry": {"type": "MultiPoint", "coordinates": [[0, 0], [0, 200]]},
                "properties": {},
            }
        )


def test_rejects_unclosed_ring():
    with pytest.raises(ValidationError):
        PlaceCreate.model_validate(
            {
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1]]]},
                "properties": {},
            }
        )


def test_accepts_polygon_with_longitude_beyond_180():
    PlaceCreate.model_validate(_square(200, 0))


def test_rejects_out_of_bounds_latitude_likely_swapped_lonlat():
    # lat=200 is a classic lon/lat swap; must be rejected (fail fast, before DB).
    with pytest.raises(ValidationError):
        PlaceCreate.model_validate(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[0, 200], [1, 200], [1, 201], [0, 201], [0, 200]]],
                },
                "properties": {},
            }
        )


# --- WKT string geometry (vendor extension) ---------------------------------


def test_accepts_wkt_string_polygon():
    feature = PlaceCreate.model_validate(_wkt_feature("POLYGON((10 10,11 10,11 11,10 11,10 10))"))
    assert feature.geometry.type == "Polygon"


def test_accepts_wkt_string_multipolygon():
    feature = PlaceCreate.model_validate(_wkt_feature("MULTIPOLYGON(((0 0,1 0,1 1,0 1,0 0)))"))
    assert feature.geometry.type == "MultiPolygon"


def test_wkt_feature_id_becomes_external_id():
    feature = PlaceCreate.model_validate(
        _wkt_feature("POLYGON((10 10,11 10,11 11,10 11,10 10))", id="plot-wkt")
    )
    assert feature.external_id == "plot-wkt"


def test_accepts_wkt_point():
    feature = PlaceCreate.model_validate(_wkt_feature("POINT(1 2)"))
    assert feature.geometry.type == "Point"


def test_rejects_wkt_geometrycollection_via_supported_discriminator():
    # Parses fine at the codec, rejected by the supported-geometry discriminator.
    with pytest.raises(ValidationError):
        PlaceCreate.model_validate(_wkt_feature("GEOMETRYCOLLECTION(POINT(1 2))"))


def test_rejects_invalid_wkt_string():
    with pytest.raises(ValidationError):
        PlaceCreate.model_validate(_wkt_feature("POLYGON((10 10,11"))


def test_rejects_ewkt_string():
    with pytest.raises(ValidationError):
        PlaceCreate.model_validate(
            _wkt_feature("SRID=4326;POLYGON((10 10,11 10,11 11,10 11,10 10))")
        )


def test_rejects_out_of_range_wkt_latitude_via_the_after_validator():
    # The mode="after" latitude check still runs on a WKT-sourced geometry.
    with pytest.raises(ValidationError):
        PlaceCreate.model_validate(_wkt_feature("POLYGON((0 200,1 200,1 201,0 201,0 200))"))


def test_wkt_and_geojson_produce_identical_hash_text():
    # THE sacred parity: WKT and the equivalent GeoJSON converge on byte-identical
    # geometry text -> identical geoid_geom_hash_default -> same geoid / 201.
    from_wkt = PlaceCreate.model_validate(_wkt_feature("POLYGON((10 10,11 10,11 11,10 11,10 10))"))
    from_geojson = PlaceCreate.model_validate(_VALID_POLYGON)
    assert geometry_to_geojson(from_wkt) == geometry_to_geojson(from_geojson)


# --- 2D-only: any Z ordinate is rejected at the boundary (422) ---------------


_Z_REJECTED = r"3D \(Z\) coordinates are not supported"


def test_rejects_3d_point():
    with pytest.raises(ValidationError, match=_Z_REJECTED):
        PlaceCreate.model_validate(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [0, 0, 5]},
                "properties": {},
            }
        )


def test_rejects_3d_polygon():
    with pytest.raises(ValidationError, match=_Z_REJECTED):
        PlaceCreate.model_validate(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[0, 0, 5], [1, 0, 5], [1, 1, 5], [0, 1, 5], [0, 0, 5]]],
                },
                "properties": {},
            }
        )


def test_rejects_3d_multipoint():
    with pytest.raises(ValidationError, match=_Z_REJECTED):
        PlaceCreate.model_validate(
            {
                "type": "Feature",
                "geometry": {"type": "MultiPoint", "coordinates": [[0, 0, 5], [5, 5, 5]]},
                "properties": {},
            }
        )


def test_rejects_mixed_2d_3d_vertices():
    # A single Z-bearing ring vertex among 2D ones must still be rejected — proves
    # the any-leaf detection, not just an all-or-nothing first-vertex check.
    with pytest.raises(ValidationError, match=_Z_REJECTED):
        PlaceCreate.model_validate(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[0, 0], [1, 0], [1, 1, 5], [0, 1], [0, 0]]],
                },
                "properties": {},
            }
        )


def test_rejects_3d_wkt_string():
    # The WKT codec rejects the Z dimension from the text, in the mode="before"
    # validator, with the same 2D-only message the GeoJSON path gets.
    with pytest.raises(ValidationError, match=_Z_REJECTED):
        PlaceCreate.model_validate(_wkt_feature("POINT Z (1 2 5)"))


def test_rejects_wkt_measured_point_m():
    # A measured (M) coordinate must be rejected, not silently dropped: dropping M
    # would mint POINT(1 2) — the silent-merge ADR-006 forbids. The WKT codec rejects
    # the M dimension from the text; this pins the REJECTION outcome at the schema.
    with pytest.raises(ValidationError):
        PlaceCreate.model_validate(_wkt_feature("POINT M (1 2 3)"))


def test_rejects_wkt_point_zm():
    with pytest.raises(ValidationError):
        PlaceCreate.model_validate(_wkt_feature("POINT ZM (1 2 3 4)"))


@pytest.mark.parametrize(
    "wkt", ["CIRCULARSTRING(0 0,1 1,2 0)", "MULTIPOINT (EMPTY, (2 3))", "POINT Z (0 0 NaN)"]
)
def test_rejects_undecodable_wkt_as_a_validation_error(wkt):
    with pytest.raises(ValidationError):
        PlaceCreate.model_validate(_wkt_feature(wkt))


# --- Identity-lattice degeneracy: rejected at the schema boundary (ADR-007) ---


def _polygon_feature(coords) -> dict:
    return {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": coords},
        "properties": {},
    }


def test_rejects_geojson_polygon_that_degenerates_on_the_lattice():
    # A valid sub-cell sliver collapses below 3 distinct 1e-7-lattice vertices:
    # it has no v2 identity, so the schema rejects it with a clear 422 message.
    with pytest.raises(ValidationError, match="identity precision"):
        PlaceCreate.model_validate(
            _polygon_feature([[[0, 0], [1, 0], [1, 1e-8], [0, 1e-8], [0, 0]]])
        )


def test_rejects_geojson_polygon_with_zero_lattice_area():
    with pytest.raises(ValidationError, match="identity precision"):
        PlaceCreate.model_validate(_polygon_feature([[[0, 0], [1, 0], [2, 1e-8], [0, 0]]]))


def test_rejects_wkt_polygon_that_degenerates_on_the_lattice():
    # Uniform for the WKT vendor extension: the same sliver as WKT text.
    with pytest.raises(ValidationError, match="identity precision"):
        PlaceCreate.model_validate(_wkt_feature("POLYGON((0 0,1 0,1 0.00000001,0 0.00000001,0 0))"))


def test_accepts_geometry_comfortably_above_the_lattice():
    # The pre-check must not reject ordinary geometry (the whole valid corpus
    # is separately pinned by the golden vectors).
    feature = PlaceCreate.model_validate(_VALID_POLYGON)
    assert feature.geometry.type == "Polygon"
