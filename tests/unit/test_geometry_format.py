"""Unit tests for the geometry-format codec layer (domain/geometry_format).

Covers the canonical-dict pivot (decode/encode), WKT edge cases (EWKT, 3D,
malformed, wrong-type input), round-tripping, and the content-negotiation
precedence matrix (``?f=`` overrides ``Accept``; unknown ``?f=`` raises).
"""

from __future__ import annotations

import time

import pytest

from accept_cases import ACCEPT_CASES
from geoid.domain.geometry_format import (
    GeometryFormat,
    _check_wkt_text,
    decode_geometry,
    encode_geometry,
    negotiate_format,
)
from geoid.domain.geometry_identity import geom_hash_v2

pytestmark = pytest.mark.unit

_WKT_POLYGON = "POLYGON((10 10,11 10,11 11,10 11,10 10))"
_WKT_MULTIPOLYGON = "MULTIPOLYGON(((0 0,1 0,1 1,0 1,0 0)))"
_GEOJSON_POLYGON = {
    "type": "Polygon",
    "coordinates": [[[10, 10], [11, 10], [11, 11], [10, 11], [10, 10]]],
}


# --- decode ------------------------------------------------------------------


def test_decode_geojson_is_identity():
    assert decode_geometry(_GEOJSON_POLYGON) == _GEOJSON_POLYGON


def test_decode_wkt_polygon_to_geojson_dict():
    result = decode_geometry(_WKT_POLYGON)
    assert result["type"] == "Polygon"
    # shapely yields nested tuples; JSON-equivalent to GeoJSON arrays.
    assert result["coordinates"][0][0] == (10.0, 10.0)


def test_decode_wkt_multipolygon_to_geojson_dict():
    result = decode_geometry(_WKT_MULTIPOLYGON)
    assert result["type"] == "MultiPolygon"


@pytest.mark.parametrize(
    "wkt",
    [
        "POLYGON Z ((0 0 1,1 0 1,1 1 1,0 1 1,0 0 1))",
        "POINT Z (0 0 NaN)",
        "POINT ZM (1 2 3 4)",
        # GEOS infers XY for these NaN third ordinates, so only the text shows them.
        "MULTIPOINT Z (0 0 NaN, 1 1 NaN)",
        "MULTIPOINT ZM (0 0 NaN NaN, 1 1 NaN NaN)",
        "MULTIPOINT (0 0 NaN, 1 1 NaN)",
        "MULTIPOINT Z EMPTY",
    ],
)
def test_decode_rejects_z_wkt_with_the_2d_only_message(wkt):
    with pytest.raises(ValueError, match=r"3D \(Z\) coordinates are not supported"):
        decode_geometry(wkt)


def test_decode_rejects_measured_wkt_with_the_measured_message():
    with pytest.raises(ValueError, match=r"measured \(M\) coordinates are not supported"):
        decode_geometry("POINT M (1 2 3)")


@pytest.mark.parametrize(
    "wkt",
    ["CIRCULARSTRING(0 0,1 1,2 0)", "CURVEPOLYGON(CIRCULARSTRING(0 0,1 1,2 0,1 -1,0 0))"],
)
def test_decode_rejects_curved_wkt_as_invalid(wkt):
    with pytest.raises(ValueError, match="invalid WKT geometry"):
        decode_geometry(wkt)


@pytest.mark.parametrize(
    "wkt",
    [
        "MULTIPOINT (EMPTY, (2 3))",
        "MULTIPOINT ((2 3), EMPTY)",
        "MULTIPOLYGON (EMPTY, ((0 0,1 0,1 1,0 1,0 0)))",
    ],
)
def test_decode_rejects_multi_geometry_with_an_empty_member(wkt):
    with pytest.raises(ValueError, match="empty member"):
        decode_geometry(wkt)


@pytest.mark.parametrize(
    ("wkt", "message"),
    [
        ("POINTS (1 2)", "unknown geometry type"),  # GEOS matches type names by prefix
        ("POINT (1 2)\x00 trailing", "control character"),  # GEOS stops at the NUL
        ("POINT (NaN NaN)", "finite"),
        ("LINESTRING (0 0, 1 NaN)", "finite"),  # NaN would break the 422 body
        ("POLYGON ((0 0, 1 0, 1 inf, 0 0))", "finite"),
    ],
)
def test_decode_rejects_wkt_text_geos_would_misread(wkt, message):
    with pytest.raises(ValueError, match=message):
        decode_geometry(wkt)


@pytest.mark.parametrize(
    ("wkt", "message"),
    [
        ("POINT\u00a0EMPTY (1 2)", "ASCII"),  # Python splits on U+00A0, GEOS does not
        ("POINT EMPTY (1 2)", "empty"),
        ("POINT (1 2), (3 4)", "after the geometry"),  # GEOS < 3.12 ignores the tail
        ("POLYGON ((0 0, 1 0, 1 1, 0 0)) (5 5)", "after the geometry"),
        ("POINT (1 2))", "after the geometry"),
        ("POLYGON ((10 10, 11", "unbalanced"),
        ("POINT (1 2 metres)", "non-numeric"),  # not the altitude message
        ("POINT (-Inf 0)", "finite"),
        ("POINT (1 2 infinity)", "3D \\(Z\\)"),  # a number, so a dimension
        ("POINT (1 2 3_0)", "non-numeric"),  # float() accepts underscores, GeoID does not
        ("POINT (1 2)\x1c", "control character"),  # Python strips it, GEOS does not
        ("POINT EMPTY", "empty"),  # shapely 2.0 cannot map an empty point
        ("MULTIPOLYGON EMPTY", "empty"),
    ],
)
def test_wkt_text_check_rejects_without_relying_on_geos(wkt, message):
    # Called directly: a strict GEOS build would mask a regression in decode().
    with pytest.raises(ValueError, match=message):
        _check_wkt_text(wkt)


def test_wkt_text_check_rejects_a_long_malformed_coordinate_quickly():
    # CPU time, not wall time: a descheduled worker must not fail a correct check.
    started = time.thread_time()
    with pytest.raises(ValueError, match="non-numeric"):
        _check_wkt_text(f"POINT (1 {'9' * 100_000}x)")
    assert time.thread_time() - started < 1.0


@pytest.mark.parametrize("value", ["1", "-1.", ".5", "+1e5", "1.5E-3"])
def test_wkt_text_check_accepts_decimal_numbers(value):
    _check_wkt_text(f"POINT ({value} 0)")


@pytest.mark.parametrize("value", ["3_0", "1.2.3", "e5", ".", "1e", "+", "0x10"])
def test_wkt_text_check_accepts_only_decimal_numbers(value):
    with pytest.raises(ValueError, match="non-numeric"):
        _check_wkt_text(f"POINT ({value} 0)")


def test_decode_accepts_lowercase_and_scientific_notation():
    assert decode_geometry("point (1e-1 -2.5E0)") == {"type": "Point", "coordinates": (0.1, -2.5)}


def test_decode_rejects_ewkt():
    with pytest.raises(ValueError, match="invalid WKT geometry"):
        decode_geometry("SRID=4326;POLYGON((10 10,11 10,11 11,10 11,10 10))")


def test_decode_rejects_malformed_wkt():
    with pytest.raises(ValueError, match="invalid WKT geometry"):
        decode_geometry("POLYGON((10 10,11")


def test_decode_rejects_garbage_string():
    with pytest.raises(ValueError, match="invalid WKT geometry"):
        decode_geometry("not wkt at all")


def test_decode_linestring_succeeds_at_codec_level():
    assert decode_geometry("LINESTRING (0 0, 1 1)")["type"] == "LineString"


@pytest.mark.parametrize(
    "wkt",
    [
        "GEOMETRYCOLLECTION(POINT(1 2))",
        "GEOMETRYCOLLECTION (MULTIPOINT (EMPTY, (2 3)))",
        "GEOMETRYCOLLECTION (CIRCULARSTRING (0 0, 1 1, 2 0))",
    ],
)
def test_decode_rejects_geometrycollection(wkt):
    with pytest.raises(ValueError, match="unsupported geometry type: GeometryCollection"):
        decode_geometry(wkt)


@pytest.mark.parametrize("bad", [None, 123, 4.5, ["POLYGON"]])
def test_decode_rejects_non_str_non_dict(bad):
    with pytest.raises(ValueError, match="GeoJSON object or a WKT string"):
        decode_geometry(bad)


# --- encode + round-trip -----------------------------------------------------


def test_encode_geojson_dict_to_wkt():
    wkt = encode_geometry(_GEOJSON_POLYGON, GeometryFormat.WKT)
    assert wkt == "POLYGON ((10 10, 11 10, 11 11, 10 11, 10 10))"


def test_encode_geojson_format_is_identity():
    assert encode_geometry(_GEOJSON_POLYGON, GeometryFormat.GEOJSON) == _GEOJSON_POLYGON


def test_wkt_round_trip_is_stable():
    # decode(WKT) -> dict -> encode(dict) -> WKT -> decode again == same dict.
    once = decode_geometry(_WKT_POLYGON)
    again = decode_geometry(encode_geometry(once, GeometryFormat.WKT))
    assert once == again


def test_wkt_keeps_every_digit_the_identity_uses():
    point = {"type": "Point", "coordinates": [10.1234567, -20.7654321]}
    again = decode_geometry(encode_geometry(point, GeometryFormat.WKT))
    assert geom_hash_v2(again) == geom_hash_v2(point)


# --- negotiate_format precedence matrix --------------------------------------


@pytest.mark.parametrize(
    ("f_param", "accept", "expected"),
    [
        (None, None, GeometryFormat.GEOJSON),
        (None, "*/*", GeometryFormat.GEOJSON),
        (None, "application/geo+json", GeometryFormat.GEOJSON),
        (None, "text/plain", GeometryFormat.WKT),
        (None, "text/plain; charset=utf-8", GeometryFormat.WKT),
        ("wkt", None, GeometryFormat.WKT),
        ("geojson", None, GeometryFormat.GEOJSON),
        ("WKT", None, GeometryFormat.WKT),  # case-insensitive
        # ?f= overrides Accept (both directions).
        ("geojson", "text/plain", GeometryFormat.GEOJSON),
        ("wkt", "application/geo+json", GeometryFormat.WKT),
    ],
)
def test_negotiate_format_precedence(f_param, accept, expected):
    assert negotiate_format(f_param, accept) is expected


@pytest.mark.parametrize("bad", ["xml", "csv", "", "shapefile"])
def test_negotiate_format_unknown_f_raises(bad):
    with pytest.raises(ValueError, match="unknown format"):
        negotiate_format(bad, None)


def test_negotiate_format_unknown_accept_defaults_to_geojson():
    # An Accept header naming no supported media type falls back to the default
    # encoding rather than erroring — only an explicit unknown ?f= is a 400.
    assert negotiate_format(None, "application/weird") is GeometryFormat.GEOJSON


@pytest.mark.parametrize(("accept", "expected"), ACCEPT_CASES)
def test_negotiate_format_ranks_json_against_text_plain(accept, expected):
    assert negotiate_format(None, accept) == expected
    # An explicit format wins over every header.
    assert negotiate_format("wkt", accept) is GeometryFormat.WKT
    assert negotiate_format("geojson", accept) is GeometryFormat.GEOJSON


def test_negotiate_format_reads_a_hostile_accept_header_in_linear_time():
    started = time.perf_counter()
    for filler in (",", ";", '"', '\\"', "text/plain,", "a;q=0.5,"):
        negotiate_format(None, "text/plain," + filler * 50_000)
    assert time.perf_counter() - started < 5
