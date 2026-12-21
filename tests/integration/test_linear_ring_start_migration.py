"""Migration 0015: a faster ring start that must not change any stored identity.

Its ``upgrade()`` ends by recomputing every stored hash with the new functions and
raises on a difference. Both outcomes are replayed here inside a transaction that is
never committed.
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from geoid.repositories import place_repo

from .migration_replay import captured_sql, replay

pytestmark = pytest.mark.integration

_REVISION = "0015_linear_ring_start"

_SQUARE = {"type": "Polygon", "coordinates": [[[1, 1], [2, 1], [2, 2], [1, 2], [1, 1]]]}
_PINCHED = {
    "type": "Polygon",
    "coordinates": [[[0, 0], [1, 0], [1, 1], [3e-8, 3e-8], [0, 1], [0, 0]]],
}
_GEOMETRIES = (
    {"type": "Point", "coordinates": [12, 40]},
    {"type": "MultiPoint", "coordinates": [[1, 1], [2, 2]]},
    _SQUARE,
    _PINCHED,
    {
        "type": "MultiPolygon",
        "coordinates": [_SQUARE["coordinates"], [[[5, 5], [6, 5], [5, 6], [5, 5]]]],
    },
)

_RECIPE_SOURCE = text(
    "SELECT proname, prosrc FROM pg_proc "
    "WHERE proname IN ('geoid_canon_ring_v2', 'geoid_least_rotation_v2') ORDER BY proname"
)


async def _public_id(session) -> uuid.UUID:
    return await session.scalar(text("SELECT id FROM collection WHERE slug = 'public'"))


async def _mint_all(session) -> None:
    collection_id = await _public_id(session)
    for geometry in _GEOMETRIES:
        result = await place_repo.insert_place(
            session,
            collection_id=collection_id,
            geojson=json.dumps(geometry),
            external_id=None,
            provenance={},
            originating_instance="test-instance",
        )
        assert result.created


async def test_upgrade_accepts_a_registry_whose_hashes_match(session):
    await replay(session, _REVISION, "downgrade")
    await _mint_all(session)  # hashed by the previous function

    await replay(session, _REVISION, "upgrade")

    assert [name for name, _ in await session.execute(_RECIPE_SOURCE)] == [
        "geoid_canon_ring_v2",
        "geoid_least_rotation_v2",
    ]


async def test_upgrade_aborts_on_a_mismatched_hash_and_keeps_the_previous_functions(session):
    await replay(session, _REVISION, "downgrade")
    await _mint_all(session)
    collection_id, wrong = await _public_id(session), uuid.uuid4()
    await session.execute(
        text(
            "INSERT INTO place (id, collection_id, geom) VALUES "
            "(:id, :c, ST_SetSRID(ST_GeomFromText('POINT(33 33)'), 4326))"
        ),
        {"id": wrong, "c": collection_id},
    )
    await session.execute(
        text(
            "INSERT INTO geoid_registry (geoid, place_id, collection_id, geom_hash) "
            "VALUES (:id, :id, :c, sha256('not this geometry'))"
        ),
        {"id": wrong, "c": collection_id},
    )
    before = (await session.execute(_RECIPE_SOURCE)).all()
    assert [name for name, _ in before] == ["geoid_canon_ring_v2"]

    with pytest.raises(DBAPIError, match="1 stored geometries would change identity"):
        async with session.begin_nested():
            await replay(session, _REVISION, "upgrade")

    assert (await session.execute(_RECIPE_SOURCE)).all() == before


async def test_downgrade_restores_the_0008_function_body(session):
    await replay(session, _REVISION, "downgrade")
    restored = (await session.execute(_RECIPE_SOURCE)).all()

    await session.execute(text("DROP FUNCTION geoid_canon_ring_v2(geometry)"))
    original = next(
        s
        for s in captured_sql("0008_identity_recipe_v2", "upgrade")
        if "FUNCTION geoid_canon_ring_v2" in s
    )
    await session.execute(text(original))

    assert (await session.execute(_RECIPE_SOURCE)).all() == restored
