"""The SDK's local checks accept and reject exactly what PlaceCreate does.

Structured inputs go through ``prepare_feature`` (what ``register`` sends); WKT goes
through the offline ``mint`` path, since online WKT is forwarded verbatim. Topology
is out of scope: the crossed polygon passes both (the database's ST_IsValid rejects
it later, and ``check_valid=True`` rejects it offline).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from fao_geoid import InvalidGeometryError, mint
from fao_geoid._inputs import prepare_feature
from geoid.schemas.place import PlaceCreate

pytestmark = pytest.mark.unit

_SQUARE = [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]


def _feature(geometry: object, **extra: object) -> dict:
    return {"type": "Feature", "geometry": geometry, **extra}


_STRUCTURED = {
    "polygon": _feature({"type": "Polygon", "coordinates": [_SQUARE]}),
    "polygon_with_hole": _feature(
        {
            "type": "Polygon",
            "coordinates": [
                [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]],
                [[1, 1], [1, 2], [2, 2], [2, 1], [1, 1]],
            ],
        }
    ),
    "point": _feature({"type": "Point", "coordinates": [12.5, -45.25]}),
    "multipoint_with_duplicates": _feature({"type": "MultiPoint", "coordinates": [[1, 1], [1, 1]]}),
    "multipolygon": _feature({"type": "MultiPolygon", "coordinates": [[_SQUARE]]}),
    "crossed_polygon": _feature(
        {"type": "Polygon", "coordinates": [[[0, 0], [4, 0], [0, 3], [3, 3], [0, 0]]]}
    ),
    "extreme_corners": _feature(
        {"type": "Polygon", "coordinates": [[[-180, -90], [180, -90], [180, 90], [-180, -90]]]}
    ),
    "id_null": _feature({"type": "Point", "coordinates": [1, 2]}, id=None),
    "id_str": _feature({"type": "Point", "coordinates": [1, 2]}, id="plot-1"),
    "id_int": _feature({"type": "Point", "coordinates": [1, 2]}, id=7),
    "id_true": _feature({"type": "Point", "coordinates": [1, 2]}, id=True),
    "id_float": _feature({"type": "Point", "coordinates": [1, 2]}, id=1.5),
    "id_list": _feature({"type": "Point", "coordinates": [1, 2]}, id=[1]),
    "mixed_empty_multipolygon": _feature({"type": "MultiPolygon", "coordinates": [[_SQUARE], []]}),
    "empty_hole_ring": _feature({"type": "Polygon", "coordinates": [_SQUARE, []]}),
    "empty_multipoint": _feature({"type": "MultiPoint", "coordinates": []}),
    "empty_polygon": _feature({"type": "Polygon", "coordinates": []}),
    "empty_multipolygon": _feature({"type": "MultiPolygon", "coordinates": []}),
    "point_z": _feature({"type": "Point", "coordinates": [1, 2, 3]}),
    "point_zm": _feature({"type": "Point", "coordinates": [1, 2, 3, 4]}),
    "point_one_ordinate": _feature({"type": "Point", "coordinates": [1]}),
    "point_nested": _feature({"type": "Point", "coordinates": [[1, 2]]}),
    "point_null": _feature({"type": "Point", "coordinates": None}),
    # ADR-012: longitude is cyclic and unbounded; latitude stays within [-90, 90].
    "lon_out_of_bounds": _feature({"type": "Point", "coordinates": [180.0000001, 0]}),
    "lon_far_out_of_bounds": _feature({"type": "Point", "coordinates": [500, 10]}),
    "lat_out_of_bounds": _feature({"type": "Point", "coordinates": [0, -90.5]}),
    "lat_over_90": _feature({"type": "Point", "coordinates": [0, 90.0000000001]}),
    "swapped_pair": _feature({"type": "Point", "coordinates": [30, 120]}),
    "huge_lon": _feature({"type": "Point", "coordinates": [1e12, 0]}),
    "overflow_lon": _feature({"type": "Point", "coordinates": [1e305, 0]}),
    "nan": _feature({"type": "Point", "coordinates": [float("nan"), 0]}),
    "infinity": _feature({"type": "Point", "coordinates": [0, float("inf")]}),
    "open_ring": _feature({"type": "Polygon", "coordinates": [_SQUARE[:-1]]}),
    "three_position_ring": _feature({"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [0, 0]]]}),
    "lattice_sliver": _feature(
        {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1e-8], [0, 1e-8], [0, 0]]]}
    ),
    "zero_area_bowtie": _feature(
        {"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]]}
    ),
    "linestring": _feature({"type": "LineString", "coordinates": [[0, 0], [1, 1]]}),
    "closed_linestring": _feature({"type": "LineString", "coordinates": _SQUARE}),
    "crossing_linestring": _feature(
        {"type": "LineString", "coordinates": [[0, 0], [2, 2], [2, 0], [0, 2]]}
    ),
    "one_position_linestring": _feature({"type": "LineString", "coordinates": [[0, 0]]}),
    "empty_linestring": _feature({"type": "LineString", "coordinates": []}),
    "degenerate_linestring": _feature({"type": "LineString", "coordinates": [[0, 0], [1e-8, 0]]}),
    "linestring_z": _feature({"type": "LineString", "coordinates": [[0, 0, 1], [1, 1, 1]]}),
    "linestring_nested": _feature({"type": "LineString", "coordinates": [[[0, 0], [1, 1]]]}),
    "multilinestring": _feature(
        {"type": "MultiLineString", "coordinates": [[[0, 0], [1, 1]], [[1, 1], [2, 0]]]}
    ),
    "multilinestring_empty_member": _feature(
        {"type": "MultiLineString", "coordinates": [[[0, 0], [1, 1]], []]}
    ),
    "multilinestring_degenerate_member": _feature(
        {"type": "MultiLineString", "coordinates": [[[0, 0], [1, 1]], [[3, 3], [3, 3]]]}
    ),
    "multilinestring_flat": _feature({"type": "MultiLineString", "coordinates": [[0, 0], [1, 1]]}),
    "linear_ring": _feature({"type": "LinearRing", "coordinates": _SQUARE}),
    "geometry_collection": _feature({"type": "GeometryCollection", "geometries": []}),
    "null_geometry": _feature(None),
}

_WKT = {
    "polygon": "POLYGON((0 0,1 0,1 1,0 1,0 0))",
    "point": "POINT (1 2)",
    "multipoint": "MULTIPOINT ((1 1), (2 2))",
    "circularstring": "CIRCULARSTRING(0 0,1 1,2 0)",
    "curvepolygon": "CURVEPOLYGON(CIRCULARSTRING(0 0,1 1,2 0,1 -1,0 0))",
    "multipoint_empty_member": "MULTIPOINT (EMPTY, (2 3))",
    "multipolygon_empty_member": "MULTIPOLYGON (EMPTY, ((0 0,1 0,1 1,0 1,0 0)))",
    "point_z_nan": "POINT Z (0 0 NaN)",
    "point_m": "POINT M (1 2 3)",
    "polygon_z": "POLYGON Z ((0 0 1,1 0 1,1 1 1,0 1 1,0 0 1))",
    "point_empty": "POINT EMPTY",
    "polygon_empty": "POLYGON EMPTY",
    "linestring": "LINESTRING (0 0, 1 1)",
    "linestring_z": "LINESTRING Z (0 0 1, 1 1 1)",
    "linestring_one_position": "LINESTRING (0 0)",
    "linestring_degenerate": "LINESTRING (0 0, 0.00000001 0)",
    "linear_ring": "LINEARRING (0 0, 1 0, 1 1, 0 0)",
    "multilinestring": "MULTILINESTRING ((0 0, 1 1), (1 1, 2 0))",
    "multilinestring_empty_member": "MULTILINESTRING ((0 0, 1 1), EMPTY)",
    "ewkt": "SRID=4326;POINT (1 2)",
    "garbage": "not wkt at all",
    "type_prefix": "POINTS (1 2)",
    "nul_tail": "POINT (1 2)\x00 trailing",
    "control_tail": "POINT (1 2)\x1c",
    "trailing_geometry": "POINT (1 2), (3 4)",
    "multipoint_z_nan": "MULTIPOINT Z (0 0 NaN, 1 1 NaN)",
    "digit_separator": "POINT (1 2 3_0)",
    "trailing_newline": "POINT (1 2)\n",
    "lon_beyond_180": "POLYGON((179.5 -17,180.0000000000001 -17,180.0000000000001 -16,179.5 -17))",
    "lat_over_90": "POINT (0 90.0000000001)",
    "huge_lon": "POINT (1e12 0)",
    "overflow_lon": "POINT (1e305 0)",
}


def _server_accepts(feature: dict) -> bool:
    try:
        PlaceCreate.model_validate(feature)
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize("name", _STRUCTURED)
def test_structured_input_parity(name):
    raw = _STRUCTURED[name]
    try:
        payload = prepare_feature(raw)
    except InvalidGeometryError:
        payload = None

    assert (payload is not None) == _server_accepts(raw)
    if payload is not None:
        sent = PlaceCreate.model_validate(payload)
        assert sent.external_id == PlaceCreate.model_validate(raw).external_id


@pytest.mark.parametrize("name", _WKT)
def test_offline_wkt_parity(name):
    wkt = _WKT[name]
    try:
        mint(wkt)
        sdk_accepts = True
    except InvalidGeometryError:
        sdk_accepts = False

    assert sdk_accepts == _server_accepts(_feature(wkt))
