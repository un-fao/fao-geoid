"""linear-time ring start: no identity change (ADR-011)

``geoid_canon_ring_v2`` (0008) starts a ring at its lowest vertex. When that vertex
repeats, it compared the full rotation from every occurrence, which is quadratic in
the ring length and reachable by an anonymous request. The start is now found with
the two-pointer minimal-rotation algorithm, which returns the same rotation in
linear time.

Every geoid stays the same, so there is no ``dedup_recipe_stamp`` row and no
empty-registry guard. Instead ``upgrade()`` ends by recomputing the hash of every
registered geometry; one difference raises and rolls the whole migration back. Its
run time therefore grows with the registry. A place without a registry row has no
hash to compare and is skipped: this change cannot cause that state.

Revision ID: 0015_linear_ring_start
Revises: 0014_lat_within_crs_area_of_use
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0015_linear_ring_start"
down_revision: str | None = "0014_lat_within_crs_area_of_use"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 1-based index of the rotation with the smallest vertex sequence. Only the first n
# entries are the ring: the caller drops the closing vertex by lowering n and leaves
# it in the arrays. A unique lowest vertex decides the start on its own, so ordinary
# rings never enter the per-vertex loop.
_LEAST_ROTATION = """
CREATE FUNCTION geoid_least_rotation_v2(xs bigint[], ys bigint[], n int)
RETURNS int
LANGUAGE plpgsql
IMMUTABLE
STRICT
PARALLEL SAFE
SET search_path = pg_catalog, public
AS $func$
DECLARE
    min_i int;
    i int := 0;
    j int := 1;
    k int := 0;
    pos_a int;
    pos_b int;
BEGIN
    SELECT gs INTO min_i
      FROM generate_series(1, n) AS gs
     ORDER BY xs[gs], ys[gs], gs
     LIMIT 1;
    IF NOT EXISTS (SELECT 1 FROM generate_series(min_i + 1, n) AS gs
                    WHERE xs[gs] = xs[min_i] AND ys[gs] = ys[min_i]) THEN
        RETURN min_i;
    END IF;

    -- i and j are the two candidate starts (0-based), k the length they agree on.
    -- On a difference the larger candidate and the k starts after it are all beaten.
    WHILE i < n AND j < n AND k < n LOOP
        pos_a := (i + k) % n + 1;
        pos_b := (j + k) % n + 1;
        IF xs[pos_a] = xs[pos_b] AND ys[pos_a] = ys[pos_b] THEN
            k := k + 1;
        ELSE
            IF xs[pos_a] > xs[pos_b]
               OR (xs[pos_a] = xs[pos_b] AND ys[pos_a] > ys[pos_b]) THEN
                i := i + k + 1;
            ELSE
                j := j + k + 1;
            END IF;
            IF i = j THEN
                j := j + 1;
            END IF;
            k := 0;
        END IF;
    END LOOP;
    RETURN least(i, j) + 1;
END;
$func$;
"""

# The 0008 body; the two markers are the only parts that differ between directions.
_CANON_RING = """
        CREATE OR REPLACE FUNCTION geoid_canon_ring_v2(ring geometry)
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
            n int;
            area numeric;
@DECLARE@            result bytea;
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
                      FROM ST_DumpPoints(ring) AS dp
                  ) q
              ) w
             WHERE px IS NULL OR x <> px OR y <> py;

            -- Wrap-around trim (cyclic dedup): subsumes the closing vertex, so no
            -- step depends on the parser's closure representation.
            n := coalesce(array_length(xs, 1), 0);
            WHILE n > 1 AND xs[n] = xs[1] AND ys[n] = ys[1] LOOP
                n := n - 1;
            END LOOP;

            IF n < 3 THEN
                RAISE EXCEPTION 'geometry degenerates at the identity precision (1e-7 deg): ring collapses to % distinct lattice vertices', n
                    USING ERRCODE = 'GD001';
            END IF;

            -- Exact integer shoelace (2x signed lattice area), accumulated in
            -- numeric: a 3-term product sum can overflow int64 at world extent.
            SELECT sum(xs[gs]::numeric * ys[gs % n + 1]::numeric
                       - xs[gs % n + 1]::numeric * ys[gs]::numeric)
              INTO area
              FROM generate_series(1, n) AS gs;
            IF area = 0 THEN
                RAISE EXCEPTION 'geometry degenerates at the identity precision (1e-7 deg): ring has zero lattice area'
                    USING ERRCODE = 'GD001';
            END IF;
            IF area < 0 THEN
                -- Orient every ring CCW (its role is positional, not encoded).
                SELECT array_agg(xs[gs] ORDER BY gs DESC), array_agg(ys[gs] ORDER BY gs DESC)
                  INTO xs, ys
                  FROM generate_series(1, n) AS gs;
            END IF;

@RING_START@            -- Serialize: big-endian int4 count, then int8 lattice pairs
            -- (int4send/int8send = two's-complement big-endian = struct '>i'/'>q').
            SELECT int4send(n)
                   || string_agg(int8send(xs[(best - 1 + gs) % n + 1])
                                 || int8send(ys[(best - 1 + gs) % n + 1]),
                                 ''::bytea ORDER BY gs)
              INTO result
              FROM generate_series(0, n - 1) AS gs;
            RETURN result;
        END;
        $func$;
        """


_DECLARE_0008 = """\
            min_i int;
            starts int[];
            best int;
            pos_a int;
            pos_b int;
            cnd int;
            step int;
"""

_RING_START_0008 = """\
            -- Rotate the lexicographically smallest (x, y) vertex to front.
            SELECT gs INTO min_i
              FROM generate_series(1, n) AS gs
             ORDER BY xs[gs], ys[gs], gs
             LIMIT 1;
            SELECT array_agg(gs) INTO starts
              FROM generate_series(1, n) AS gs
             WHERE xs[gs] = xs[min_i] AND ys[gs] = ys[min_i];

            -- Tie-break (a lattice pinch repeats the minimum): pick the rotation
            -- with the smallest vertex sequence — element-wise integer compare,
            -- identical to the Python mirror's tuple comparison.
            best := starts[1];
            FOR cnd IN 2 .. array_length(starts, 1) LOOP
                FOR step IN 0 .. n - 1 LOOP
                    pos_a := (starts[cnd] - 1 + step) % n + 1;
                    pos_b := (best - 1 + step) % n + 1;
                    IF xs[pos_a] <> xs[pos_b] OR ys[pos_a] <> ys[pos_b] THEN
                        IF xs[pos_a] < xs[pos_b]
                           OR (xs[pos_a] = xs[pos_b] AND ys[pos_a] < ys[pos_b]) THEN
                            best := starts[cnd];
                        END IF;
                        EXIT;
                    END IF;
                END LOOP;
            END LOOP;

"""

_DECLARE_0015 = """\
            best int;
"""

_RING_START_0015 = """\
            -- Start at the rotation with the smallest vertex sequence, which starts
            -- at the lexicographically smallest (x, y) vertex.
            best := geoid_least_rotation_v2(xs, ys, n);

"""

_SELF_CHECK = """
DO $check$
DECLARE
    changed bigint;
BEGIN
    SELECT count(*) INTO changed
      FROM place p
      JOIN geoid_registry r ON r.geoid = p.id
     WHERE geoid_geom_hash_default(p.geom) IS DISTINCT FROM r.geom_hash;
    IF changed > 0 THEN
        RAISE EXCEPTION '% stored geometries would change identity: the new ring start does not '
            'reproduce their registered geom_hash. Nothing was applied (ADR-011).', changed;
    END IF;
END
$check$;
"""


def _canon_ring(declare: str, ring_start: str) -> str:
    return _CANON_RING.replace("@DECLARE@", declare).replace("@RING_START@", ring_start)


def upgrade() -> None:
    op.execute(_LEAST_ROTATION)
    op.execute(_canon_ring(_DECLARE_0015, _RING_START_0015))
    op.execute(_SELF_CHECK)


def downgrade() -> None:
    op.execute(_canon_ring(_DECLARE_0008, _RING_START_0008))
    op.execute("DROP FUNCTION geoid_least_rotation_v2(bigint[], bigint[], int);")
