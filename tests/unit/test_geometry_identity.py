"""Unit tests for the v2 identity recipe reference (``domain/geometry_identity``).

These pin the frozen ADR-007 spec: half-even quantization on the exact IEEE
product, the canonical byte layout, the start of a ring or line whose lowest vertex
repeats, sub-cell duplicate collapse, and degeneracy rejection. The golden vectors
(``test_dedup_vectors.py``) pin which shapes share an identity. The integration suite
separately pins this module byte-identical to the SQL ``geoid_geom_hash_v2``.
"""

from __future__ import annotations

import random
import struct
import time

import pytest

from fao_geoid._identity import _canon_line, _least_rotation
from geoid.domain import geometry_identity as gi

pytestmark = pytest.mark.unit


def _polygon(*rings) -> dict:
    return {"type": "Polygon", "coordinates": [list(r) for r in rings]}


_SQUARE = _polygon([[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]])


# --- Quantization: half-even on the exact double product ----------------------


@pytest.mark.parametrize(
    ("coord", "expected"),
    [
        (0.0, 0),
        (-0.0, 0),  # the integer lattice has no -0 by construction
        (1e-7, 1),
        (-1e-7, -1),
        (5e-8, 0),  # exact .5 tie -> even (0), not up (1)
        (-5e-8, 0),  # exact -.5 tie -> even (0), not away (-1)
        (1.5e-7, 2),  # 1.5 tie -> even (2)
        (2.5e-7, 2),  # 2.5 tie -> even (2), not up (3)
        (1e-8, 0),  # sub-cell jitter absorbed
        (20.00000004, 200_000_000),  # 0.4 cells above -> snaps down
        (20.00000006, 200_000_001),  # 0.6 cells above -> snaps up
        (180.0, 1_800_000_000),
        (-180.0, -1_800_000_000),
        (90.0, 900_000_000),
        (-90.0, -900_000_000),
    ],
)
def test_quantize_known_answers(coord, expected):
    assert gi.quantize(coord) == expected


# --- Canonical byte layout ----------------------------------------------------


def test_point_negative_coordinate_is_signed_big_endian():
    got = gi.canonical_bytes({"type": "Point", "coordinates": [1e-7, -1e-7]})
    assert got == b"\x02\x01" + struct.pack(">qq", 1, -1)


def test_unit_square_byte_layout():
    # 1 ring, 4 vertices, CCW from the lexicographically smallest vertex (0,0).
    ring = struct.pack(">i", 4) + struct.pack(
        ">8q", 0, 0, gi.SCALE, 0, gi.SCALE, gi.SCALE, 0, gi.SCALE
    )
    assert gi.canonical_bytes(_SQUARE) == b"\x02\x03" + struct.pack(">i", 1) + ring


def test_multipoint_sorted_byte_layout():
    got = gi.canonical_bytes({"type": "MultiPoint", "coordinates": [[5, 5], [0, 0]]})
    body = (
        struct.pack(">i", 2)
        + struct.pack(">qq", 0, 0)
        + struct.pack(">qq", 5 * gi.SCALE, 5 * gi.SCALE)
    )
    assert got == b"\x02\x02" + body


# --- Start vertex when the lowest vertex repeats -------------------------------


def _rotations(points: list) -> list[list]:
    return [points[i:] + points[:i] for i in range(len(points))]


def test_least_rotation_matches_brute_force():
    rng = random.Random(20_261_221)
    for _ in range(3_000):
        # A tiny alphabet and repeated blocks make ties the normal case.
        block = [(rng.randint(0, 1), rng.randint(0, 2)) for _ in range(rng.randint(1, 6))]
        points = block * rng.randint(1, 5)
        if rng.random() < 0.5:
            points[rng.randrange(len(points))] = (rng.randint(0, 1), rng.randint(0, 2))
        start = _least_rotation(points)
        assert 0 <= start < len(points)
        assert points[start:] + points[:start] == min(_rotations(points)), points


def test_a_long_periodic_ring_hashes_in_linear_time():
    # Comparing every tied start takes minutes at this size; linear is well under 1 s.
    lap = [[0, 0], [1, 0], [0, 1]]
    ring = [lap[i % 3] for i in range(99_999)]
    started = time.perf_counter()
    gi.canonical_bytes(_polygon([*ring, ring[0]]))
    assert time.perf_counter() - started < 5


# --- Cyclic duplicate collapse -------------------------------------------------


def test_sub_cell_duplicate_vertices_collapse():
    # Two listed vertices one lattice cell apart in the input text but identical
    # after quantization collapse to one.
    near_dup = _polygon([[0, 0], [1, 0], [1.00000001, 0], [1, 1], [0, 1], [0, 0]])
    assert gi.canonical_bytes(near_dup) == gi.canonical_bytes(_SQUARE)


# --- Degeneracy: reject, never merge or vanish ---------------------------------


def test_collapses_to_collinear_is_rejected():
    collinear = _polygon([[0, 0], [1, 0], [2, 1e-8], [0, 0]])
    with pytest.raises(gi.DegenerateGeometryError, match="zero lattice area"):
        gi.canonical_bytes(collinear)


def test_ring_collapsing_below_three_vertices_is_rejected():
    dot = _polygon([[0, 0], [1e-8, 0], [0, 1e-8], [0, 0]])
    with pytest.raises(gi.DegenerateGeometryError, match="lattice vertices"):
        gi.canonical_bytes(dot)


def test_degenerate_hole_is_rejected():
    outer = [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]]
    sliver_hole = [[2, 2], [3, 2], [3, 2.00000001], [2, 2]]
    with pytest.raises(gi.DegenerateGeometryError):
        gi.canonical_bytes(_polygon(outer, sliver_hole))


# --- Lines (ADR-013) ------------------------------------------------------------


def _line(*positions) -> dict:
    return {"type": "LineString", "coordinates": [list(p) for p in positions]}


def _multiline(*lines) -> dict:
    return {"type": "MultiLineString", "coordinates": [[list(p) for p in line] for line in lines]}


_A, _B, _C, _D = (0, 0), (1, 0), (1, 1), (0, 1)
_OPEN = _line(_A, _B, _C)
_CLOSED = _line(_A, _B, _C, _D, _A)


def test_open_line_byte_layout_starts_at_the_smaller_endpoint():
    body = struct.pack(">i", 3) + struct.pack(">6q", 0, 0, gi.SCALE, 0, gi.SCALE, gi.SCALE)
    assert gi.canonical_bytes(_line(_C, _B, _A)) == b"\x02\x05" + body


def test_closed_line_byte_layout_keeps_the_closing_vertex():
    # Forward from (0,0) goes to (1,0), backward to (0,1): backward is smaller.
    s = gi.SCALE
    body = struct.pack(">i", 5) + struct.pack(">10q", 0, 0, 0, s, s, s, s, 0, 0, 0)
    assert gi.canonical_bytes(_CLOSED) == b"\x02\x05" + body


def test_multiline_byte_layout_sorts_members():
    s = gi.SCALE
    first = struct.pack(">i", 2) + struct.pack(">4q", 0, 0, s, 0)
    second = struct.pack(">i", 2) + struct.pack(">4q", s, 0, s, s)
    expected = b"\x02\x06" + struct.pack(">i", 2) + first + second
    assert gi.canonical_bytes(_multiline([_C, _B], [_A, _B])) == expected


def test_sub_cell_repeated_points_of_a_line_collapse():
    repeated = _line(_A, _B, _B, (1.00000001, 0), _C, _C)
    assert gi.canonical_bytes(repeated) == gi.canonical_bytes(_OPEN)


@pytest.mark.parametrize(
    "geometry",
    [
        _line((0, 0), (1e-8, 0)),
        _line((3, 3), (3, 3), (3, 3)),
        _multiline([_A, _B], [(5, 5), (5, 5)]),
        _multiline([_A, _B], []),
    ],
    ids=["snaps_to_a_point", "one_point_repeated", "bad_member", "empty_member"],
)
def test_degenerate_lines_are_rejected(geometry):
    with pytest.raises(gi.DegenerateGeometryError, match="line collapses to"):
        gi.canonical_bytes(geometry)


def test_canonical_line_matches_brute_force():
    # The rule stated directly: the smallest sequence among every allowed listing.
    rng = random.Random(20_261_222)
    for _ in range(3_000):
        cells = [(rng.randint(-1, 1), rng.randint(0, 1)) for _ in range(rng.randint(2, 6))]
        cells = cells * rng.randint(1, 3)
        if rng.random() < 0.6:
            cells.append(cells[0])
        points = [p for i, p in enumerate(cells) if i == 0 or p != cells[i - 1]]
        if len(points) < 2:
            continue
        if points[0] == points[-1]:
            ring = points[:-1]
            listings = [[*r, r[0]] for d in (ring, ring[::-1]) for r in _rotations(d)]
        else:
            listings = [points, points[::-1]]
        degrees = [[x / 1e7, y / 1e7] for x, y in cells]
        assert _canon_line(degrees) == min(listings), cells


# --- Malformed input -----------------------------------------------------------


def test_unsupported_type_is_rejected():
    with pytest.raises(ValueError, match="unsupported geometry type"):
        gi.canonical_bytes({"type": "GeometryCollection", "geometries": []})


def test_empty_geometry_is_rejected():
    with pytest.raises(ValueError, match="empty"):
        gi.canonical_bytes({"type": "MultiPoint", "coordinates": []})


def test_three_dimensional_position_is_rejected():
    with pytest.raises(ValueError, match="2D"):
        gi.canonical_bytes({"type": "Point", "coordinates": [0, 0, 5]})
