"""Offline mint: inputs, validation and the one-or-many contract."""

from __future__ import annotations

import subprocess
import sys
from decimal import Decimal
from uuid import UUID

import pytest

import fao_geoid
from fao_geoid import InvalidGeometryError, mint, mint_many

pytestmark = pytest.mark.unit

UNIT_SQUARE = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
UNIT_SQUARE_GEOID = UUID("169dc6c3-af8c-80d4-a0b3-436d1bbbde86")
CROSSED = {"type": "Polygon", "coordinates": [[[0, 0], [4, 0], [0, 3], [3, 3], [0, 0]]]}


class _GeoInterface:
    def __init__(self, mapping: dict) -> None:
        self.__geo_interface__ = mapping


def test_recipe_version_is_v2():
    assert fao_geoid.RECIPE_VERSION == "v2"


@pytest.mark.parametrize(
    "value",
    [
        UNIT_SQUARE,
        {"type": "Feature", "id": "plot-1", "geometry": UNIT_SQUARE, "properties": {"a": 1}},
        _GeoInterface(UNIT_SQUARE),
        {"type": "Polygon", "coordinates": (((1, 1), (0, 1), (0, 0), (1, 0), (1, 1)),)},
        {"type": "Polygon", "coordinates": [[[Decimal(0), "0"], [1.0, 0], [1, 1], [0, 1], [0, 0]]]},
    ],
    ids=["geometry", "feature", "geo_interface", "rotated_cw_tuples", "decimal_and_str"],
)
def test_mint_accepts_every_input_form(value):
    assert mint(value) == UNIT_SQUARE_GEOID


def test_mint_gives_a_line_and_its_reverse_one_geoid():
    line = {"type": "LineString", "coordinates": [[0, 0], [2, 1], [5, 3]]}
    reverse = {"type": "LineString", "coordinates": [[5, 3], [2, 1], [0, 0]]}
    assert mint(line) == mint(reverse)


def test_check_valid_accepts_a_self_crossing_line():
    pytest.importorskip("shapely")
    crossing = {"type": "LineString", "coordinates": [[0, 0], [2, 2], [2, 0], [0, 2]]}
    assert mint(crossing, check_valid=True) == mint(crossing)


def test_mint_of_wkt_matches_geojson():
    pytest.importorskip("shapely")
    assert mint("POLYGON((0 0,1 0,1 1,0 1,0 0))") == UNIT_SQUARE_GEOID


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"type": "LinearRing", "coordinates": [[0, 0], [1, 1]]}, "unsupported geometry type"),
        ({"type": "GeometryCollection", "geometries": []}, "unsupported geometry type"),
        ({"type": "LineString", "coordinates": [[0, 0]]}, "at least 2"),
        ({"type": "LineString", "coordinates": [[0, 0], [1e-8, 0]]}, "degenerates"),
        ({"type": "MultiLineString", "coordinates": [[[0, 0], [1, 1]], []]}, "at least 2"),
        ({"type": "MultiPoint", "coordinates": []}, "geometry is empty"),
        ({"type": "Point", "coordinates": [0, 0, 5]}, "2D-only"),
        ({"type": "Point", "coordinates": [float("nan"), 0]}, "finite numbers"),
        ({"type": "Point", "coordinates": [0, float("inf")]}, "finite numbers"),
        ({"type": "Point", "coordinates": [0, 90.0000000001]}, "latitude out of range"),
        ({"type": "Point", "coordinates": [30, 120]}, "swapped pair"),
        ({"type": "Point", "coordinates": [1e12, 0]}, "identity lattice"),
        ({"type": "Point", "coordinates": [1e305, 0]}, "identity lattice"),
        ({"type": "Point", "coordinates": ["x", 0]}, "must be numbers"),
        ({"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1]]]}, "closed"),
        ({"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [0, 0]]]}, "at least 4"),
        ({"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1e-8], [0, 0]]]}, "degenerates"),
        (
            {"type": "MultiPolygon", "coordinates": [UNIT_SQUARE["coordinates"], []]},
            "polygon has no rings",
        ),
        ({"type": "Feature", "geometry": None}, "geometry is required"),
        ({"type": "FeatureCollection", "features": []}, "_many"),
        (42, "expected a GeoJSON geometry"),
    ],
)
def test_mint_rejects_invalid_input(value, message):
    with pytest.raises(InvalidGeometryError, match=message) as info:
        mint(value)
    assert info.value.index is None


def test_mint_accepts_longitude_beyond_180_because_longitude_is_cyclic():
    # ADR-012: only latitude is range-checked. A wrapped longitude mints its own geoid
    # (GeoID identifies the submitted geometry, not the location).
    assert mint({"type": "Point", "coordinates": [181, 0]}) != mint(
        {"type": "Point", "coordinates": [-179, 0]}
    )
    mint({"type": "Point", "coordinates": [180.0000000000001, -90]})


def test_invalid_geometry_error_is_a_value_error():
    with pytest.raises(ValueError):
        mint({"type": "Point", "coordinates": [0, 95]})


@pytest.mark.parametrize(
    ("wkt", "message"),
    [
        ("POINT Z (1 2 3)", "3D \\(Z\\)"),
        ("POINT M (1 2 3)", "measured \\(M\\)"),
        ("GEOMETRYCOLLECTION (POINT (1 2))", "unsupported geometry type: GeometryCollection"),
        ("MULTIPOINT Z (0 0 NaN, 1 1 NaN)", "3D \\(Z\\)"),  # GEOS infers XY here
        ("MULTIPOINT (0 0 NaN, 1 1 NaN)", "3D \\(Z\\)"),
        ("POINTS (1 2)", "unknown geometry type"),  # GEOS matches type names by prefix
        ("POINT (1 2)\x00 trailing", "control character"),  # GEOS stops at the NUL
        ("POINT (1 2)\x1c", "control character"),  # Python strips it, GEOS does not
        ("POINT (1 2), (3 4)", "after the geometry"),  # GEOS < 3.12 ignores the tail
        ("POINT (1 2 metres)", "non-numeric"),
        ("POINT (1 2 3_0)", "non-numeric"),  # float() accepts digit separators
        ("POINT (0x10 2)", "non-numeric"),
        ("POINT EMPTY", "empty"),
        ("LINESTRING (0 0, 1 NaN)", "finite"),
    ],
)
def test_mint_of_wkt_rejects_what_the_server_decoder_rejects(wkt, message):
    # No shapely skip: the text check runs before shapely is imported.
    with pytest.raises(InvalidGeometryError, match=message):
        mint(wkt)


def test_mint_rejects_a_feature_id_the_server_rejects():
    feature = {"type": "Feature", "id": True, "geometry": UNIT_SQUARE}
    with pytest.raises(InvalidGeometryError, match="feature id"):
        mint(feature)


def test_mint_many_coerces_malformed_rows_without_aborting_the_batch():
    point = {"type": "Point", "coordinates": [1, 2]}
    rows = [{"type": ["Point"], "coordinates": [1, 2]}, {"type": {}, "coordinates": []}, point]
    assert mint_many(rows, errors="coerce") == [None, None, mint(point)]


def test_mint_many_coerces_a_shapely_multipoint_with_an_empty_member():
    shapely = pytest.importorskip("shapely")
    broken = shapely.from_wkt("MULTIPOINT (EMPTY, (1 2))")  # __geo_interface__ raises
    assert mint_many([broken, UNIT_SQUARE], errors="coerce") == [None, UNIT_SQUARE_GEOID]


def test_mint_many_accepts_the_sequence_protocol():
    class Rows:
        def __getitem__(self, index):
            if index:
                raise IndexError(index)
            return UNIT_SQUARE

    assert mint_many(Rows()) == [UNIT_SQUARE_GEOID]


def test_mint_does_not_check_topology_by_default():
    assert isinstance(mint(CROSSED), UUID)


def test_check_valid_rejects_a_self_intersecting_polygon():
    pytest.importorskip("shapely")
    with pytest.raises(InvalidGeometryError, match="not valid"):
        mint(CROSSED, check_valid=True)
    assert mint(UNIT_SQUARE, check_valid=True) == UNIT_SQUARE_GEOID


def test_mint_many_keeps_input_order_and_duplicates():
    point = {"type": "Point", "coordinates": [1, 2]}
    assert mint_many([UNIT_SQUARE, point, UNIT_SQUARE]) == [
        UNIT_SQUARE_GEOID,
        mint(point),
        UNIT_SQUARE_GEOID,
    ]


def test_mint_many_accepts_a_feature_collection_in_any_form():
    collection = {
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "geometry": UNIT_SQUARE, "properties": None}],
    }
    assert mint_many(collection) == [UNIT_SQUARE_GEOID]
    assert mint_many(_GeoInterface(collection)) == [UNIT_SQUARE_GEOID]
    assert mint_many(iter([UNIT_SQUARE])) == [UNIT_SQUARE_GEOID]


def test_mint_many_of_nothing_is_empty():
    assert mint_many([]) == []


def test_mint_many_raise_reports_the_input_index():
    bad = {"type": "Point", "coordinates": [0, 95]}
    with pytest.raises(InvalidGeometryError, match="input 1: latitude out of range") as info:
        mint_many([UNIT_SQUARE, bad])
    assert info.value.index == 1


def test_mint_many_coerce_puts_none_at_invalid_positions():
    bad = {"type": "Point", "coordinates": [0, 95]}
    assert mint_many([bad, UNIT_SQUARE], errors="coerce") == [None, UNIT_SQUARE_GEOID]


@pytest.mark.parametrize("values", ["POINT (1 2)", UNIT_SQUARE, _GeoInterface(UNIT_SQUARE), 7])
def test_mint_many_rejects_a_single_input(values):
    with pytest.raises(TypeError, match="expected an iterable"):
        mint_many(values)


def test_mint_many_rejects_an_unknown_errors_mode():
    with pytest.raises(ValueError, match="errors must be"):
        mint_many([], errors="ignore")


def test_star_import_works_without_the_http_extra():
    code = (
        "import sys; sys.modules['httpx'] = None\n"
        "from fao_geoid import *\n"
        "square = {'type': 'Polygon', 'coordinates': [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}\n"
        "print(mint(square))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(UNIT_SQUARE_GEOID)
