"""Bound latitude by the CRS area of use; leave longitude unchecked (ADR-012)

Replaces the application-only ±180/±90 gate with a database rule derived from
the CRS itself. ``geoid_lat_within_area_of_use(g)`` reads the area of use of
``g``'s SRID from the EPSG/PROJ database (``postgis_srs``, PostGIS 3.4+) and
compares the geometry's latitude extent with it, inclusive. Longitude is cyclic
(OGC API Features §7.13.2), so it gets no range check: GAUL units with vertices
at 180.0000000000001 or -180.000005437 become mintable, and no stored identity
changes because the new rule is strictly looser than the old one.

``postgis_srs`` is a set-returning function, so a CHECK cannot call it
directly; the IMMUTABLE SQL wrapper does. The IMMUTABLE label is nominal: the
answer comes from proj.db and could in principle change after a PROJ/EPSG
upgrade (irrelevant for EPSG:4326, "World"). ``COALESCE(..., false)`` makes the
check fail closed when the SRID has no area of use; a CHECK passes on NULL. The
guard refuses to migrate where ``postgis_srs('EPSG','4326')`` is not the
expected [-90, 90], so an environment without a usable proj.db fails the deploy
instead of rejecting every write. Identity/dedup SQL untouched: NO
``dedup_recipe_stamp`` row.

Revision ID: 0014_lat_within_crs_area_of_use
Revises: 0013_drop_predecessor_id
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0014_lat_within_crs_area_of_use"
down_revision: str | None = "0013_drop_predecessor_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PROJ_GUARD = """
DO $guard$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM postgis_srs('EPSG', '4326')
        WHERE ST_Y(point_sw) = -90 AND ST_Y(point_ne) = 90
    ) THEN
        RAISE EXCEPTION 'latitude-bounds migration refuses to run: postgis_srs(''EPSG'', ''4326'') '
            'does not report the [-90, 90] area of use, so PROJ''s proj.db is missing or unusable '
            'here and the CHECK would reject every insert (ADR-012).';
    END IF;
END
$guard$;
"""


def upgrade() -> None:
    op.execute(_PROJ_GUARD)
    op.execute(
        """
        CREATE FUNCTION geoid_lat_within_area_of_use(g geometry)
        RETURNS boolean
        LANGUAGE sql
        IMMUTABLE
        STRICT
        PARALLEL SAFE
        SET search_path = pg_catalog, public
        AS $func$
            SELECT COALESCE(
                (SELECT ST_YMin(g) >= ST_Y(s.point_sw) AND ST_YMax(g) <= ST_Y(s.point_ne)
                   FROM postgis_srs('EPSG', ST_SRID(g)::text) AS s),
                false);
        $func$;
        """
    )
    op.execute(
        "ALTER TABLE place ADD CONSTRAINT ck_place_geom_lat_in_crs_area "
        "CHECK (geoid_lat_within_area_of_use(geom)) NOT VALID;"
    )
    op.execute("ALTER TABLE place VALIDATE CONSTRAINT ck_place_geom_lat_in_crs_area;")


def downgrade() -> None:
    op.execute("ALTER TABLE place DROP CONSTRAINT ck_place_geom_lat_in_crs_area;")
    op.execute("DROP FUNCTION geoid_lat_within_area_of_use(geometry);")
