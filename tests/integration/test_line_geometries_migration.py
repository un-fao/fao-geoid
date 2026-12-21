"""Migration 0016: lines are added and no other geometry's hash moves.

Replayed inside a transaction that is never committed: down to 0015, hash points and
polygons with the previous functions, up again, compare.
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from geoid.repositories import place_repo
from geoid.repositories._pg_errors import pg_fields

from .migration_replay import captured_sql, replay

pytestmark = pytest.mark.integration

_REVISION = "0016_support_line_geometries"

_SQUARE = [[[1, 1], [2, 1], [2, 2], [1, 2], [1, 1]]]
_EXISTING_TYPES = (
    {"type": "Point", "coordinates": [12.3456789, -40.5]},
    {"type": "MultiPoint", "coordinates": [[2, 2], [1, 1], [1, 1]]},
    {"type": "Polygon", "coordinates": _SQUARE},
    {
        "type": "Polygon",
        "coordinates": [[[0, 0], [1, 0], [1, 1], [3e-8, 3e-8], [0, 1], [0, 0]]],
    },
    {"type": "MultiPolygon", "coordinates": [[[[5, 5], [6, 5], [5, 6], [5, 5]]], _SQUARE]},
)
_LINE = {"type": "LineString", "coordinates": [[0, 0], [1, 1]]}

_HASHES = text("SELECT id, geoid_geom_hash_default(geom) FROM place")


async def _mint(session, geometry: dict) -> uuid.UUID:
    result = await place_repo.insert_place(
        session,
        collection_id=await session.scalar(text("SELECT id FROM collection WHERE slug='public'")),
        geojson=json.dumps(geometry),
        external_id=None,
        provenance={},
        originating_instance="test-instance",
    )
    assert result.created
    return result.geoid


async def _function_source(session, name: str) -> str:
    return await session.scalar(text("SELECT prosrc FROM pg_proc WHERE proname = :n"), {"n": name})


async def test_upgrade_keeps_the_hash_of_every_existing_type(session):
    await replay(session, _REVISION, "downgrade")
    for geometry in _EXISTING_TYPES:
        await _mint(session, geometry)
    baseline = dict((await session.execute(_HASHES)).all())
    assert len(baseline) == len(_EXISTING_TYPES)

    await replay(session, _REVISION, "upgrade")

    assert dict((await session.execute(_HASHES)).all()) == baseline
    registry = await session.execute(text("SELECT geoid, geom_hash FROM geoid_registry"))
    assert dict(registry.all()) == baseline
    await _mint(session, _LINE)


async def test_upgrade_adds_no_recipe_stamp(session):
    count = text("SELECT count(*) FROM dedup_recipe_stamp")
    before = await session.scalar(count)
    await replay(session, _REVISION, "downgrade")
    await replay(session, _REVISION, "upgrade")
    assert await session.scalar(count) == before


async def test_downgrade_aborts_while_a_line_is_stored(session):
    await _mint(session, _LINE)

    with pytest.raises(IntegrityError) as info:
        async with session.begin_nested():
            await replay(session, _REVISION, "downgrade")

    assert pg_fields(info.value) == ("ck_place_geom_is_supported", "23514")
    assert await session.scalar(text("SELECT count(*) FROM place")) == 1


async def test_downgrade_restores_the_0008_dispatcher(session):
    name = "geoid_canonical_bytes_v2"
    await replay(session, _REVISION, "downgrade")
    restored = await _function_source(session, name)
    assert await _function_source(session, "geoid_canon_line_v2") is None

    await session.execute(text(f"DROP FUNCTION {name}(geometry)"))
    (original,) = (
        s for s in captured_sql("0008_identity_recipe_v2", "upgrade") if f"FUNCTION {name}" in s
    )
    await session.execute(text(original))

    assert await _function_source(session, name) == restored
