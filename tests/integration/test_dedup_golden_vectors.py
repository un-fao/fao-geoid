"""The golden-vector corpus against a real PostGIS — pins the DEPLOYED v2 identity
recipe byte-identical to the pure-Python reference.

The corpus (scripts/data/dedup_golden_vectors_v2.json) is generated with no database;
the deploy canary (``scripts/dedup_vectors.py --check``) re-validates it against the
live Cloud SQL engine after each migrate.
"""

from __future__ import annotations

import json
from pathlib import Path

import dedup_vectors
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from geoid.domain import geometry_identity
from geoid.repositories._pg_errors import SQLSTATE_DEGENERATE_GEOMETRY, sqlstate_of

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = ROOT / "scripts" / "data" / "dedup_golden_vectors_v2.json"

_FIXTURE = json.loads(FIXTURE_PATH.read_text())
_VECTORS = _FIXTURE["vectors"]
_HASH_VECTORS = [vector for vector in _VECTORS if vector["expect"] == "hash"]
_ERROR_VECTORS = [vector for vector in _VECTORS if vector["expect"] == "error"]
_GEOM = "ST_SetSRID(ST_GeomFromGeoJSON(:geojson), 4326)"  # the production parse path
_V2_SQL = text(f"SELECT encode(geoid_geom_hash_v2({_GEOM}), 'hex')")
_WKT_SQL = text("SELECT encode(geoid_geom_hash_v2(ST_GeomFromText(:wkt, 4326)), 'hex')")
_BYTES_SQL = text(f"SELECT geoid_canonical_bytes_v2({_GEOM})")


async def _digest(session, stmt, vector) -> str:
    params = {"geojson": json.dumps(vector["geojson"])}
    return (await session.execute(stmt, params)).scalar_one()


@pytest.fixture
def sync_conn(_migrated):
    import psycopg

    dsn = _migrated.replace("postgresql+asyncpg://", "postgresql://")
    with psycopg.connect(dsn, autocommit=True) as conn:
        yield conn


@pytest.mark.parametrize("vector", _HASH_VECTORS, ids=lambda vector: vector["name"])
async def test_deployed_digest_matches_fixture_and_reference(read_only_session, vector):
    deployed = await _digest(read_only_session, _V2_SQL, vector)
    assert deployed == vector["sha256"], (
        f"deployed geoid_geom_hash_v2 drifted from the pinned corpus on "
        f"{vector['name']!r} — the SQL recipe no longer matches the frozen spec"
    )
    assert geometry_identity.geom_hash_v2(vector["geojson"]).hex() == vector["sha256"], (
        f"the Python reference drifted from the pinned corpus on {vector['name']!r}"
    )
    if vector.get("wkt"):
        from_wkt = await read_only_session.execute(_WKT_SQL, {"wkt": vector["wkt"]})
        assert from_wkt.scalar_one() == vector["sha256"]


@pytest.mark.parametrize("vector", _HASH_VECTORS, ids=lambda vector: vector["name"])
async def test_canonical_bytes_parity_sql_vs_reference(read_only_session, vector):
    # Byte-level, not just digest-level: an assembly/sort/endianness divergence
    # must surface as the exact differing bytes.
    sql_bytes = (
        await read_only_session.execute(_BYTES_SQL, {"geojson": json.dumps(vector["geojson"])})
    ).scalar_one()
    assert bytes(sql_bytes) == geometry_identity.canonical_bytes(vector["geojson"])


@pytest.mark.parametrize("vector", _ERROR_VECTORS, ids=lambda vector: vector["name"])
async def test_degenerate_vector_raises_gd001_in_sql_and_the_reference(read_only_session, vector):
    with pytest.raises(DBAPIError) as exc_info:
        await _digest(read_only_session, _V2_SQL, vector)
    assert sqlstate_of(exc_info.value) == SQLSTATE_DEGENERATE_GEOMETRY
    await read_only_session.rollback()
    with pytest.raises(geometry_identity.DegenerateGeometryError):
        geometry_identity.geom_hash_v2(vector["geojson"])


def test_check_vectors_passes_in_full_on_any_engine(sync_conn):
    # The script the deploy canary and bootstrap run: under v2 there is no
    # advisory drift allowance — every vector must match on this container
    # exactly as on Cloud SQL.
    run_sql = dedup_vectors._psycopg_run_sql(sync_conn)
    dedup_vectors.ensure_v2_deployed(run_sql)
    report = dedup_vectors.check_vectors(run_sql, dedup_vectors.load_fixture())
    assert report.failures == ()
    assert report.passed == len(_VECTORS)
