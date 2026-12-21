"""accept LineString/MultiLineString: two type tags in recipe v2 + the geom-type CHECK (ADR-013)

Adds ``geoid_canon_line_v2`` and two branches in ``geoid_canonical_bytes_v2``
(``0x05`` LineString, ``0x06`` MultiLineString), then widens
``ck_place_geom_is_supported``. Two lines are the same when their snapped vertex
sequences match, ignoring direction, and ignoring the start vertex on closed lines.

NO ``dedup_recipe_stamp`` row. Unlike 0005, the recipe SQL does change here, but only
by adding types it used to reject: the bytes of every type accepted so far are the
same, so the latest stamp still describes every stored hash. For the same reason
there is no empty-registry guard.

``ck_place_geom_is_valid`` needs no change: ``ST_IsValid`` accepts a self-crossing line.

DOWNGRADE IS EFFECTIVELY ONE-WAY once lines are stored, as in 0005: re-adding the old
CHECK validates existing rows and aborts on the first line, before anything is lost.

Revision ID: 0016_support_line_geometries
Revises: 0015_linear_ring_start
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0016_support_line_geometries"
down_revision: str | None = "0015_linear_ring_start"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# One line to int4 count || count x (int8 qx || int8 qy), closing vertex included.
_CANON_LINE = """
CREATE FUNCTION geoid_canon_line_v2(line geometry)
RETURNS bytea
LANGUAGE plpgsql
IMMUTABLE
STRICT
PARALLEL SAFE
SET search_path = pg_catalog, public
AS $func$
DECLARE
    xs bigint[];
    ys bigint[];
    rx bigint[];
    ry bigint[];
    n int;
    m int;
    fwd int := 1;
    rev int := 1;
    pos_f int;
    pos_r int;
    result bytea;
BEGIN
    -- Quantize every listed vertex, drop consecutive duplicates (forward pass).
    SELECT array_agg(x ORDER BY i), array_agg(y ORDER BY i)
      INTO xs, ys
      FROM (
          SELECT i, x, y,
                 lag(x) OVER (ORDER BY i) AS px,
                 lag(y) OVER (ORDER BY i) AS py
          FROM (
              SELECT dp.path[1] AS i,
                     geoid_quantize_v2(ST_X(dp.geom)) AS x,
                     geoid_quantize_v2(ST_Y(dp.geom)) AS y
              FROM ST_DumpPoints(line) AS dp
          ) q
      ) w
     WHERE px IS NULL OR x <> px OR y <> py;

    n := coalesce(array_length(xs, 1), 0);
    IF n < 2 THEN
        RAISE EXCEPTION 'geometry degenerates at the identity precision (1e-7 deg): line collapses to % distinct lattice vertices', n
            USING ERRCODE = 'GD001';
    END IF;

    -- m counts the vertices to orient: a closed line leaves out its closing vertex,
    -- which is written again below by wrapping around.
    m := n;
    IF xs[1] = xs[n] AND ys[1] = ys[n] THEN
        m := n - 1;
    END IF;
    SELECT array_agg(xs[gs] ORDER BY gs DESC), array_agg(ys[gs] ORDER BY gs DESC)
      INTO rx, ry
      FROM generate_series(1, m) AS gs;
    IF m < n THEN
        fwd := geoid_least_rotation_v2(xs, ys, m);
        rev := geoid_least_rotation_v2(rx, ry, m);
    END IF;

    -- Keep the direction with the smaller vertex sequence. An open line is decided
    -- by its first step, because its endpoints differ.
    FOR step IN 0 .. m - 1 LOOP
        pos_f := (fwd - 1 + step) % m + 1;
        pos_r := (rev - 1 + step) % m + 1;
        IF xs[pos_f] <> rx[pos_r] OR ys[pos_f] <> ry[pos_r] THEN
            IF rx[pos_r] < xs[pos_f]
               OR (rx[pos_r] = xs[pos_f] AND ry[pos_r] < ys[pos_f]) THEN
                xs := rx;
                ys := ry;
                fwd := rev;
            END IF;
            EXIT;
        END IF;
    END LOOP;

    SELECT int4send(n)
           || string_agg(int8send(xs[(fwd - 1 + gs) % m + 1])
                         || int8send(ys[(fwd - 1 + gs) % m + 1]),
                         ''::bytea ORDER BY gs)
      INTO result
      FROM generate_series(0, n - 1) AS gs;
    RETURN result;
END;
$func$;
"""

# The 0008 dispatcher; the marker is where the line branches go.
_CANONICAL_BYTES = r"""
        CREATE OR REPLACE FUNCTION geoid_canonical_bytes_v2(g geometry)
        RETURNS bytea
        LANGUAGE plpgsql
        IMMUTABLE
        STRICT
        PARALLEL SAFE
        SET search_path = pg_catalog, public
        AS $func$
        DECLARE
            gtype text := GeometryType(g);
        BEGIN
            IF ST_IsEmpty(g) THEN
                RAISE EXCEPTION 'geometry is empty: it carries no coordinates'
                    USING ERRCODE = 'check_violation';
            END IF;
            CASE gtype
                WHEN 'POINT' THEN
                    RETURN '\x0201'::bytea
                        || int8send(geoid_quantize_v2(ST_X(g)))
                        || int8send(geoid_quantize_v2(ST_Y(g)));
                WHEN 'MULTIPOINT' THEN
                    -- Members sorted by (x, y), duplicates KEPT (no silent merge).
                    RETURN (
                        SELECT '\x0202'::bytea || int4send(count(*)::int)
                            || string_agg(int8send(qx) || int8send(qy), ''::bytea ORDER BY qx, qy)
                          FROM (SELECT geoid_quantize_v2(ST_X(dp.geom)) AS qx,
                                       geoid_quantize_v2(ST_Y(dp.geom)) AS qy
                                  FROM ST_DumpPoints(g) AS dp) pts);
                WHEN 'POLYGON' THEN
                    RETURN '\x0203'::bytea || geoid_canon_polygon_body_v2(g);
                WHEN 'MULTIPOLYGON' THEN
                    RETURN (
                        SELECT '\x0204'::bytea || int4send(ST_NumGeometries(g))
                            || string_agg(pb, ''::bytea ORDER BY pb)
                          FROM (SELECT geoid_canon_polygon_body_v2(ST_GeometryN(g, gs)) AS pb
                                  FROM generate_series(1, ST_NumGeometries(g)) AS gs) parts);@LINES@
                ELSE
                    RAISE EXCEPTION 'unsupported geometry type for identity: %', gtype
                        USING ERRCODE = 'check_violation';
            END CASE;
        END;
        $func$;
"""

_LINE_BRANCHES = r"""
                WHEN 'LINESTRING' THEN
                    RETURN '\x0205'::bytea || geoid_canon_line_v2(g);
                WHEN 'MULTILINESTRING' THEN
                    -- Members sorted by canonical bytes, duplicates KEPT, touching
                    -- members never merged. ST_Dump reads the parts once.
                    RETURN (
                        SELECT '\x0206'::bytea || int4send(count(*)::int)
                            || string_agg(lb, ''::bytea ORDER BY lb)
                          FROM (SELECT geoid_canon_line_v2(d.geom) AS lb
                                  FROM ST_Dump(g) AS d) parts);"""

_SUPPORTED_BEFORE = "'POINT','MULTIPOINT','POLYGON','MULTIPOLYGON'"
_SUPPORTED_AFTER = f"{_SUPPORTED_BEFORE},'LINESTRING','MULTILINESTRING'"


def _set_supported_types(types: str) -> None:
    op.execute("ALTER TABLE place DROP CONSTRAINT ck_place_geom_is_supported;")
    op.execute(
        "ALTER TABLE place ADD CONSTRAINT ck_place_geom_is_supported "
        f"CHECK (GeometryType(geom) IN ({types}));"
    )


def upgrade() -> None:
    op.execute(_CANON_LINE)
    op.execute(_CANONICAL_BYTES.replace("@LINES@", _LINE_BRANCHES))
    _set_supported_types(_SUPPORTED_AFTER)


def downgrade() -> None:
    _set_supported_types(_SUPPORTED_BEFORE)
    op.execute(_CANONICAL_BYTES.replace("@LINES@", ""))
    op.execute("DROP FUNCTION geoid_canon_line_v2(geometry);")
