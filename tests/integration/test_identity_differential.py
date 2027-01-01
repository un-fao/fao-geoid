"""Seeded differential test: ``fao_geoid`` vs the SQL twin, byte for byte.

The golden corpus pins hand-picked cases; this test generates about 2,000 more
from a fixed seed, aimed at the places two implementations of the recipe could
disagree: exact half-lattice ties, negative values and -0.0, the ±180/±90
extremes, pinched rings whose minimum vertex repeats, hole and part ordering,
duplicate MultiPoint members, and 5,000-vertex rings. For each one the canonical
bytes, the digest and the UUID must match the database exactly.
"""

from __future__ import annotations

import functools
import hashlib
import json
import random
import time

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from fao_geoid._identity import (
    DegenerateGeometryError,
    canonical_bytes,
    geoid_from_geom_hash,
    geoid_v2,
)
from geoid.repositories._pg_errors import SQLSTATE_DEGENERATE_GEOMETRY, sqlstate_of

pytestmark = pytest.mark.integration

SEED = 20_250_711
COUNT = 2_000
_LATTICE = 1e-7

_BATCH_SQL = text(
    """
    SELECT geoid_canonical_bytes_v2(g),
           geoid_geom_hash_v2(g),
           geoid_from_geom_hash(geoid_geom_hash_v2(g))
    FROM unnest(CAST(:geoms AS text[])) WITH ORDINALITY AS t(raw, ord),
         LATERAL (SELECT ST_SetSRID(ST_GeomFromGeoJSON(raw), 4326) AS g) AS parsed
    ORDER BY ord
    """
)
_SINGLE_SQL = text("SELECT geoid_geom_hash_v2(ST_SetSRID(ST_GeomFromGeoJSON(:g), 4326))")

# The wrapper production inserts call.
_DEFAULT_SQL = text("SELECT geoid_geom_hash_default(ST_SetSRID(ST_GeomFromGeoJSON(:g), 4326))")


def _coordinate(rng: random.Random, limit: float) -> float:
    """A coordinate drawn from a mix of generic, tie, signed-zero and extreme values."""
    roll = rng.random()
    if roll < 0.15:  # half-lattice ties (most land exactly on .5 after the multiply)
        bound = int(limit * 1e7) - 1
        return (rng.randint(-bound, bound) + 0.5) / 1e7
    if roll < 0.20:
        return rng.choice([limit, -limit, 0.0, -0.0])
    if roll < 0.30:  # near the extremes
        return rng.choice([1, -1]) * (limit - rng.random() * 1e-5)
    return rng.uniform(-limit, limit)


def _point(rng: random.Random) -> list[float]:
    return [_coordinate(rng, 180.0), _coordinate(rng, 90.0)]


def _ring(rng: random.Random, vertices: int) -> list[list[float]]:
    """A closed star-shaped ring around a random centre, randomly rotated/reversed."""
    cx, cy = rng.uniform(-170, 170), rng.uniform(-80, 80)
    radius = rng.choice([1e-5, 1e-3, 0.1, 5.0])
    angles = sorted(rng.random() for _ in range(vertices))
    ring = []
    for a in angles:
        r = radius * rng.uniform(0.3, 1.0)
        x = cx + r * (2 * (a - 0.5))
        y = cy + r * rng.uniform(-1, 1) * (1 if a < 0.5 else -1)
        ring.append([x, y])
    if rng.random() < 0.3:  # consecutive duplicate vertices collapse on the lattice
        i = rng.randrange(len(ring))
        ring.insert(i, list(ring[i]))
    shift = rng.randrange(len(ring))
    ring = ring[shift:] + ring[:shift]
    if rng.random() < 0.5:
        ring.reverse()
    return [*ring, list(ring[0])]


def _pinched_ring(rng: random.Random) -> list[list[float]]:
    """Two lobes joined at the ring's minimum vertex, which therefore repeats."""
    x, y = rng.uniform(-170, 170), rng.uniform(-80, 80)
    s = rng.choice([1e-4, 0.01, 1.0])
    a = [x, y]
    lobes = [[x + 2 * s, y], [x + 2 * s, y + s], a, [x + s, y + 2 * s], [x, y + 2 * s]]
    ring = [a, *lobes]
    shift = rng.randrange(len(ring))
    ring = ring[shift:] + ring[:shift]
    return [*ring, list(ring[0])]


def _polygon(rng: random.Random, vertices: int) -> list[list[list[float]]]:
    rings = [_ring(rng, vertices)]
    for _ in range(rng.choice([0, 0, 1, 2, 3])):
        rings.append(_ring(rng, rng.randint(3, 8)))
    holes = rings[1:]
    rng.shuffle(holes)
    return [rings[0], *holes]


def _sliver(rng: random.Random) -> dict:
    """A polygon thinner than one lattice cell: degenerate in both implementations."""
    x, y = rng.uniform(-170, 170), rng.uniform(-80, 80)
    h = rng.choice([1e-9, 3e-8])
    ring = [[x, y], [x + 1, y], [x + 1, y + h], [x, y + h], [x, y]]
    return {"type": "Polygon", "coordinates": [ring]}


def _geometry(rng: random.Random, index: int) -> dict:
    if index % 40 == 39:
        return _sliver(rng)
    kind = index % 6
    if kind == 0:
        return {"type": "Point", "coordinates": _point(rng)}
    if kind == 1:
        points = [_point(rng) for _ in range(rng.randint(1, 6))]
        points += [list(rng.choice(points)) for _ in range(rng.randint(0, 2))]  # duplicates
        rng.shuffle(points)
        return {"type": "MultiPoint", "coordinates": points}
    if kind == 2:
        return {"type": "Polygon", "coordinates": [_pinched_ring(rng)]}
    vertices = 5_000 if index % 400 == 3 else rng.randint(3, 40)
    if kind in (3, 4):
        return {"type": "Polygon", "coordinates": _polygon(rng, vertices)}
    parts = [_polygon(rng, rng.randint(3, 12)) for _ in range(rng.randint(1, 4))]
    if rng.random() < 0.2:
        parts.append(json.loads(json.dumps(rng.choice(parts))))  # duplicate part
    rng.shuffle(parts)
    return {"type": "MultiPolygon", "coordinates": parts}


@functools.cache
def _corpus() -> tuple[list[dict], list[dict]]:
    rng = random.Random(SEED)
    hashable, degenerate = [], []
    for index in range(COUNT):
        geometry = _geometry(rng, index)
        try:
            canonical_bytes(geometry)
        except DegenerateGeometryError:
            degenerate.append(geometry)
        else:
            hashable.append(geometry)
    return hashable, degenerate


def _positions(coordinates: list) -> list[list[float]]:
    if coordinates and isinstance(coordinates[0], float):
        return [coordinates]
    return [p for item in coordinates for p in _positions(item)]


def test_generator_reaches_the_risky_cases():
    hashable, degenerate = _corpus()
    values = [v for g in hashable for p in _positions(g["coordinates"]) for v in p]
    assert len(hashable) > 0.9 * COUNT
    assert degenerate
    assert sum(1 for v in values if (v * 1e7) % 1 == 0.5) > 100
    assert {180.0, -180.0, 90.0, -90.0} <= set(values)
    assert any(str(v) == "-0.0" for v in values)
    assert any(len(g["coordinates"][0]) > 5_000 for g in hashable if g["type"] == "Polygon")


async def _assert_python_and_sql_agree(session, geometries: list[dict], seed: int) -> None:
    for start in range(0, len(geometries), 250):
        batch = geometries[start : start + 250]
        rows = (await session.execute(_BATCH_SQL, {"geoms": [json.dumps(g) for g in batch]})).all()
        assert len(rows) == len(batch)
        for offset, (geometry, (sql_bytes, sql_hash, sql_uuid)) in enumerate(
            zip(batch, rows, strict=True)
        ):
            where = f"seed={seed} index={start + offset}: {json.dumps(geometry)[:300]}"
            python_bytes = canonical_bytes(geometry)
            assert bytes(sql_bytes) == python_bytes, where
            assert bytes(sql_hash) == hashlib.sha256(python_bytes).digest(), where
            assert sql_uuid == geoid_v2(geometry) == geoid_from_geom_hash(bytes(sql_hash)), where


async def test_python_and_sql_agree_byte_for_byte(read_only_session):
    hashable, _ = _corpus()
    await _assert_python_and_sql_agree(read_only_session, hashable, SEED)


PERIODIC_SEED = 20_261_221


def _periodic_ring(rng: random.Random) -> list[list[float]]:
    """A few vertices walked several times, sometimes with one vertex swapped.

    The lowest vertex repeats once per lap, so the start is decided deep into the
    sequence, or never (every lap starts an equal rotation).
    """
    x, y = rng.randint(-170, 170), rng.randint(-80, 80)
    lap = [[x, y], [x + 1, y], [x + 1, y + 1], [x, y + 1], [x - 1, y + 2]][: rng.randint(3, 5)]
    ring = [list(p) for p in lap * rng.randint(2, 12)]
    if rng.random() < 0.6:
        ring[rng.randrange(len(ring))] = list(rng.choice([*lap, [x + 2, y + 2]]))
    shift = rng.randrange(len(ring))
    ring = ring[shift:] + ring[:shift]
    if rng.random() < 0.5:
        ring.reverse()
    return [*ring, list(ring[0])]


async def test_python_and_sql_agree_on_periodic_rings(read_only_session):
    rng = random.Random(PERIODIC_SEED)
    rings = [{"type": "Polygon", "coordinates": [_periodic_ring(rng)]} for _ in range(300)]
    await _assert_python_and_sql_agree(read_only_session, rings, PERIODIC_SEED)


async def test_a_long_periodic_ring_hashes_in_linear_time(read_only_session):
    # Every third vertex ties for the start. Comparing all ties is quadratic: at this
    # size it would hit the 30 s statement timeout.
    lap = [[0, 0], [1, 0], [0, 1]]
    ring = [lap[i % 3] for i in range(99_999)]
    geometry = {"type": "Polygon", "coordinates": [[*ring, ring[0]]]}
    expected = hashlib.sha256(canonical_bytes(geometry)).digest()

    started = time.perf_counter()
    digest = await read_only_session.scalar(_DEFAULT_SQL, {"g": json.dumps(geometry)})
    elapsed = time.perf_counter() - started

    assert bytes(digest) == expected
    print(f"\n99,999-vertex periodic ring: {elapsed:.1f}s in SQL")
    assert elapsed < 20


async def test_sql_rejects_what_python_rejects_as_degenerate(read_only_session):
    _, degenerate = _corpus()
    for geometry in degenerate[:50]:
        with pytest.raises(DBAPIError) as info:
            await read_only_session.execute(_SINGLE_SQL, {"g": json.dumps(geometry)})
        assert sqlstate_of(info.value) == SQLSTATE_DEGENERATE_GEOMETRY, json.dumps(geometry)
        await read_only_session.rollback()


LINE_SEED = 20_261_222


def _line_coordinates(rng: random.Random, kind: int) -> list[list[float]]:
    """An open, closed or periodic closed line; vertices repeat and cross freely."""
    if kind == 2:
        ring = _periodic_ring(rng)
        return [*ring, [v + rng.choice([0, 3e-8]) for v in ring[0]]]  # closes on the lattice
    points = [_point(rng) for _ in range(rng.randint(2, 30))]
    if rng.random() < 0.3:  # shared x, so y decides the comparison
        points = [[points[0][0], y] for _, y in points]
    if rng.random() < 0.5:  # revisit earlier vertices, sometimes back to back
        points += [list(rng.choice(points)) for _ in range(rng.randint(1, 6))]
    if rng.random() < 0.3:
        points.insert(1, list(points[0]))
    return [*points, list(points[0])] if kind == 1 else points


def _line_corpus() -> tuple[list[dict], list[dict]]:
    rng = random.Random(LINE_SEED)
    hashable, degenerate = [], []
    for index in range(600):
        if index % 30 == 29:
            x, y = _point(rng)
            geometry = {"type": "LineString", "coordinates": [[x, y], [x, y], [x, y]]}
        elif index % 4 == 3:
            members = [_line_coordinates(rng, rng.randrange(3)) for _ in range(rng.randint(1, 5))]
            if rng.random() < 0.4:
                members.append(list(reversed(rng.choice(members))))  # a duplicate member
            geometry = {"type": "MultiLineString", "coordinates": members}
        else:
            geometry = {"type": "LineString", "coordinates": _line_coordinates(rng, index % 4)}
        try:
            canonical_bytes(geometry)
        except DegenerateGeometryError:
            degenerate.append(geometry)
        else:
            hashable.append(geometry)
    return hashable, degenerate


async def test_python_and_sql_agree_on_lines(read_only_session):
    hashable, _ = _line_corpus()
    assert len(hashable) > 550
    await _assert_python_and_sql_agree(read_only_session, hashable, LINE_SEED)


async def test_sql_rejects_the_lines_python_rejects(read_only_session):
    _, degenerate = _line_corpus()
    assert degenerate
    good, dot = [[0, 0], [1, 1]], [[5, 5], [5, 5]]
    degenerate.append({"type": "MultiLineString", "coordinates": [good, dot]})
    for geometry in degenerate:
        with pytest.raises(DBAPIError) as info:
            await read_only_session.execute(_SINGLE_SQL, {"g": json.dumps(geometry)})
        assert sqlstate_of(info.value) == SQLSTATE_DEGENERATE_GEOMETRY, json.dumps(geometry)
        await read_only_session.rollback()


@pytest.mark.parametrize(
    "geometry",
    [
        {
            "type": "LineString",
            "coordinates": [[[0, 0], [1, 0], [0, 1]][i % 3] for i in range(100_000)],
        },
        {
            "type": "MultiLineString",
            "coordinates": [[[i * 0.01, 0], [i * 0.01, 1], [i * 0.01, 2]] for i in range(10_000)],
        },
    ],
    ids=["long_periodic_closed_line", "many_members"],
)
async def test_large_lines_hash_well_inside_the_statement_timeout(read_only_session, geometry):
    expected = hashlib.sha256(canonical_bytes(geometry)).digest()
    started = time.perf_counter()
    digest = await read_only_session.scalar(_DEFAULT_SQL, {"g": json.dumps(geometry)})
    elapsed = time.perf_counter() - started
    assert bytes(digest) == expected
    print(f"\n{geometry['type']}: {elapsed:.1f}s in SQL")
    assert elapsed < 20
