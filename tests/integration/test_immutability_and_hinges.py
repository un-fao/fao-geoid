"""Integration tests for immutability (DB trigger) and the two federation hinges."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from geoid.domain.identifiers import geoid_from_geom_hash

pytestmark = pytest.mark.integration


async def _mint(client, unit_square_ccw) -> str:
    resp = await client.post("/collections/public/items", json=unit_square_ccw)
    assert resp.status_code == 201
    return resp.json()["geoid"]


async def test_update_on_place_is_blocked_by_trigger(client, session, unit_square_ccw):
    geoid = await _mint(client, unit_square_ccw)
    with pytest.raises(DBAPIError, match=r"UPDATE is not allowed \(corrections mint a new geoid\)"):
        await session.execute(
            text("UPDATE place SET external_id = 'hacked' WHERE id = :id"), {"id": geoid}
        )


async def test_delete_on_place_is_blocked_by_trigger(client, session, unit_square_ccw):
    geoid = await _mint(client, unit_square_ccw)
    with pytest.raises(DBAPIError):
        await session.execute(text("DELETE FROM place WHERE id = :id"), {"id": geoid})


async def test_predecessor_id_is_fully_dropped(session):
    column_count = (
        await session.execute(
            text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'place' AND column_name = 'predecessor_id'"
            )
        )
    ).scalar_one()
    assert column_count == 0


async def test_geoid_registry_hinge_populated_on_mint(client, session, unit_square_ccw):
    geoid = await _mint(client, unit_square_ccw)
    row = (
        (
            await session.execute(
                text(
                    "SELECT r.place_id, "
                    "       encode(r.geom_hash, 'hex') AS stored, "
                    "       encode(geoid_geom_hash_default(p.geom), 'hex') AS recomputed "
                    "FROM geoid_registry r JOIN place p ON p.id = r.place_id "
                    "WHERE r.geoid = :g"
                ),
                {"g": geoid},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert str(row["place_id"]) == geoid
    # The relocation: the dedup geom_hash now lives on (and is enforced by)
    # geoid_registry, written by the arbiter CTE via geoid_geom_hash_default —
    # populated, 32-byte sha256, and equal to the canonical recipe over the geom.
    assert len(row["stored"]) == 64
    assert row["stored"] == row["recomputed"]
    assert geoid == str(geoid_from_geom_hash(bytes.fromhex(row["stored"])))


async def test_geometry_uniqueness_is_enforced_on_the_registry_only(session):
    tables = await session.execute(
        text(
            "SELECT conname, conrelid::regclass::text FROM pg_constraint "
            "WHERE conname IN ('uq_geoid_registry_geom_hash', 'uq_place_geom_hash')"
        )
    )
    assert tables.all() == [("uq_geoid_registry_geom_hash", "geoid_registry")]


async def test_change_log_hinge_records_create(client, session, unit_square_ccw):
    geoid = await _mint(client, unit_square_ccw)
    row = (
        await session.execute(
            text("SELECT op, payload FROM change_log WHERE geoid = :g ORDER BY seq DESC LIMIT 1"),
            {"g": geoid},
        )
    ).first()
    assert row is not None
    assert row[0] == "create"
    # The payload shape is the future federation pull-feed contract (0001 trigger);
    # pin the exact key set so a trigger change can't silently drift it.
    assert set(row[1]) == {"external_id", "originating_instance"}


@pytest.mark.parametrize(
    "statement",
    ["UPDATE geoid_registry SET geom_hash = '\\x00'", "DELETE FROM change_log"],
)
async def test_hinge_tables_are_append_only(client, session, unit_square_ccw, statement):
    await _mint(client, unit_square_ccw)
    with pytest.raises(DBAPIError, match="append-only"):
        await session.execute(text(statement))
