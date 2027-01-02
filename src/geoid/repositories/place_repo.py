"""Place data access: the arbiter-CTE insert and the read queries."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# Geometry built identically everywhere: GeoJSON -> geometry, SRID pinned to 4326.
_GEOM_EXPR = "ST_SetSRID(ST_GeomFromGeoJSON(:geojson), 4326)"


@dataclass(frozen=True)
class InsertResult:
    geoid: uuid.UUID
    created: bool  # True = newly minted; False = an identical geometry already exists
    # The incumbent's collection when created=False (None on the winner path). It
    # backs ONLY the service's registry-drift guard: a resolvable incumbent must
    # exist before the idempotent mint returns its geoid.
    collection_slug: str | None = None


# Built once: text() parses the bind parameters on every call, which a 4,000-feature
# bulk upload would repeat per row.
_INSERT_STMT = text(
    f"""
    WITH calc AS MATERIALIZED (
        -- Inlining would compute the geometry hash again for geoid_from_geom_hash.
        SELECT g, geoid_geom_hash_default(g) AS h
        FROM (SELECT {_GEOM_EXPR} AS g) src
    ),
    ids AS (
        SELECT g, h, geoid_from_geom_hash(h) AS geoid FROM calc
    ),
    arb AS (
        INSERT INTO geoid_registry (geoid, place_id, collection_id, geom_hash)
        SELECT geoid, geoid, :collection_id, h FROM ids
        ON CONFLICT ON CONSTRAINT uq_geoid_registry_geom_hash DO NOTHING
        RETURNING geoid
    ),
    ins AS (
        INSERT INTO place (
            id, collection_id, geom, external_id, provenance,
            originating_instance
        )
        SELECT
            i.geoid, :collection_id, i.g, :external_id,
            CAST(:provenance AS jsonb), :originating_instance
        FROM ids i
        JOIN arb a ON a.geoid = i.geoid
        RETURNING id
    )
    SELECT
        COALESCE(r.geoid, i.geoid) AS geoid,
        EXISTS (SELECT 1 FROM ins) AS created,
        c.slug AS incumbent_slug
    FROM ids i
    LEFT JOIN geoid_registry r ON r.geom_hash = i.h
    LEFT JOIN collection c ON c.id = r.collection_id
    """
)


async def geometry_invalid_reason(session: AsyncSession, geojson: str) -> str:
    """Human-readable reason a geometry failed the DB CHECK — ERROR PATH ONLY.

    Called only after an insert raised a 23514 check violation, so the geometry
    already parsed; this recovers which rule it broke for the 422 body. Keeping it
    off the happy path is the write-path optimization. Order matters: the identity
    recipe raises 23514 for an empty geometry before any place CHECK runs, so that is
    named first; then the latitude CHECK, whose geometry ST_IsValidReason would call
    "Valid Geometry" (ADR-012); then validity. An unsupported type never gets here:
    ``PlaceCreate`` builds the GeoJSON and accepts only the supported ones.
    """
    stmt = text(
        "SELECT ST_IsEmpty(g) AS empty, ST_SRID(g) AS srid, "
        "ST_YMin(g) AS ymin, ST_YMax(g) AS ymax, "
        "geoid_lat_within_area_of_use(g) AS lat_ok, ST_IsValidReason(g) AS reason "
        f"FROM (SELECT {_GEOM_EXPR} AS g) s"
    )
    row = (await session.execute(stmt, {"geojson": geojson})).mappings().one()
    if row["empty"]:
        return "geometry is empty: it carries no coordinates"
    if not row["lat_ok"]:
        return (
            f"latitude out of range for the EPSG:{row['srid']} area of use: "
            f"lat spans [{row['ymin']}, {row['ymax']}]; GeoJSON is lon,lat — "
            "check for a swapped pair"
        )
    return row["reason"]


async def _resolve_incumbent(session: AsyncSession, geojson: str) -> str | None:
    """Re-read the incumbent's collection slug after losing to a concurrent winner.

    The in-statement LEFT JOIN misses a winner that committed after the statement's
    snapshot. One re-read is enough: ``ON CONFLICT DO NOTHING`` waits for an
    uncommitted winner to finish and skips the row only if it committed, so the fresh
    snapshot this statement takes under READ COMMITTED always shows it (REPEATABLE READ
    would break this). Without the re-read that window would raise spurious 500s from the
    service's drift guard.
    Returns None on genuine recipe drift.
    """
    stmt = text(
        "SELECT c.slug "
        "FROM geoid_registry r JOIN collection c ON c.id = r.collection_id "
        f"WHERE r.geom_hash = geoid_geom_hash_default({_GEOM_EXPR})"
    )
    return (await session.execute(stmt, {"geojson": geojson})).scalar_one_or_none()


async def insert_place(
    session: AsyncSession,
    *,
    collection_id: uuid.UUID,
    geojson: str,
    external_id: str | None,
    provenance: dict[str, Any],
    originating_instance: str | None,
) -> InsertResult:
    """Insert a place; an identical geometry ANYWHERE in the catalog dedups.

    Single-statement arbiter CTE. The geoid and the dedup ``geom_hash`` come from one
    DB-side hash, so they cannot drift, and the place row is written only if the
    ``geoid_registry`` insert won. An external_id or CHECK failure on the place leg rolls
    the registry row back too (no orphan).

    A duplicate geometry returns no row instead of raising, with one exception: a
    concurrent loser can trip the registry primary key (23505), which the service
    retries once. The final SELECT prefers the STORED registry geoid: on a drifted row it
    can differ from the derived one, and the returned geoid must resolve.

    A loser whose snapshot predates the winner's commit does not see the incumbent's
    collection; ``_resolve_incumbent`` re-reads it. If it is still missing
    (``collection_slug=None``, genuine recipe drift), the service raises
    ``RegistryConsistencyError`` (500).

    When a submission duplicates BOTH a geometry and an external_id, the geometry wins:
    the place leg inserts no row, so its external_id index is never touched and the
    request yields the incumbent geoid (201), not the external_id 409.
    """
    params = {
        "collection_id": collection_id,
        "geojson": geojson,
        "external_id": external_id,
        "provenance": json.dumps(provenance),
        "originating_instance": originating_instance,
    }
    row = (await session.execute(_INSERT_STMT, params)).first()
    geoid, created = row[0], row[1]
    if created:
        return InsertResult(geoid=geoid, created=True)

    slug = row[2] if row[2] is not None else await _resolve_incumbent(session, geojson)
    return InsertResult(geoid=geoid, created=False, collection_slug=slug)


# --- Read path --------------------------------------------------------------

_READ_COLUMNS = """
    p.id AS geoid,
    c.slug AS collection_slug,
    ST_AsGeoJSON(p.geom) AS geometry,
    p.external_id,
    p.provenance,
    p.created_at,
    p.originating_instance
"""

# Listings are geometry-free (PlaceRecord): never pay ST_AsGeoJSON or ship
# provenance for rows whose geometry the response discards.
_LIST_COLUMNS = """
    p.id AS geoid,
    c.slug AS collection_slug,
    p.external_id,
    p.created_at
"""


# The public resolvers answer with the geometry only, so they read nothing else.
_PUBLIC_SELECT = "SELECT id AS geoid, ST_AsGeoJSON(geom) AS geometry FROM place"


async def get_by_geoid(session: AsyncSession, geoid: uuid.UUID) -> dict[str, Any] | None:
    stmt = text(f"{_PUBLIC_SELECT} WHERE id = :geoid")
    row = (await session.execute(stmt, {"geoid": geoid})).mappings().first()
    return dict(row) if row else None


async def get_by_geoids(session: AsyncSession, geoids: list[uuid.UUID]) -> list[dict[str, Any]]:
    """Every existing row among ``geoids`` in ONE query, in no particular order."""
    stmt = text(f"{_PUBLIC_SELECT} WHERE id = ANY(:geoids)")
    rows = (await session.execute(stmt, {"geoids": geoids})).mappings().all()
    return [dict(row) for row in rows]


async def get_by_external_id(
    session: AsyncSession, collection_id: uuid.UUID, external_id: str
) -> dict[str, Any] | None:
    stmt = text(
        f"""
        SELECT {_READ_COLUMNS}
        FROM place p JOIN collection c ON c.id = p.collection_id
        WHERE p.collection_id = :collection_id AND p.external_id = :external_id
        """
    )
    row = (
        (await session.execute(stmt, {"collection_id": collection_id, "external_id": external_id}))
        .mappings()
        .first()
    )
    return dict(row) if row else None


async def list_by_creator(
    session: AsyncSession, created_by: str, *, limit: int, offset: int
) -> list[dict[str, Any]]:
    """The caller's own mints, newest first (backs ``GET /me/geoids``).

    Filter + ORDER BY ride ``place_provenance_created_by_idx`` (migration 0009);
    ``id`` tiebreaks equal timestamps for a stable page order.
    """
    stmt = text(
        f"""
        SELECT {_LIST_COLUMNS}
        FROM place p JOIN collection c ON c.id = p.collection_id
        WHERE p.provenance->>'created_by' = :created_by
        ORDER BY p.created_at DESC, p.id
        LIMIT :limit OFFSET :offset
        """
    )
    rows = (
        (await session.execute(stmt, {"created_by": created_by, "limit": limit, "offset": offset}))
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


async def list_by_collection(
    session: AsyncSession, collection_id: uuid.UUID, *, limit: int, offset: int
) -> list[dict[str, Any]]:
    """A collection's items, newest first (the sysadmin-only /manage inventory).

    # ponytail: unindexed sort — 0007 dropped the (collection_id, created_at, id)
    # paging index as write amplification; this admin-only inventory tolerates the
    # seq-scan sort. Re-add that index if the listing ever gets hot.
    """
    stmt = text(
        f"""
        SELECT {_LIST_COLUMNS}
        FROM place p JOIN collection c ON c.id = p.collection_id
        WHERE p.collection_id = :collection_id
        ORDER BY p.created_at DESC, p.id
        LIMIT :limit OFFSET :offset
        """
    )
    rows = (
        (
            await session.execute(
                stmt, {"collection_id": collection_id, "limit": limit, "offset": offset}
            )
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


async def collection_extents(
    session: AsyncSession, collection_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[float, float, float, float]]:
    """The real CRS84 bbox of each collection that has places, in ONE query."""
    if not collection_ids:
        return {}
    stmt = text(
        """
        SELECT collection_id, ST_XMin(e), ST_YMin(e), ST_XMax(e), ST_YMax(e)
        FROM (
            SELECT collection_id, ST_Extent(geom) AS e
            FROM place
            WHERE collection_id = ANY(:ids)
            GROUP BY collection_id
        ) s
        """
    )
    rows = (await session.execute(stmt, {"ids": collection_ids})).all()
    return {r[0]: (r[1], r[2], r[3], r[4]) for r in rows}
