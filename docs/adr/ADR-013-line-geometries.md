# ADR-013 — Accept LineString and MultiLineString geometries

- **Status:** Accepted — 2026-12-21
- **Amends:** [ADR-005](ADR-005-point-geometries.md) (which left lines out),
  [ADR-007](ADR-007-identity-recipe-v2.md) (two type tags and a line rule),
  [ADR-011](ADR-011-python-client.md) (when the frozen recipe file may be edited)
- **Implemented by:** migration `0016_support_line_geometries` (`geoid_canon_line_v2`, two branches in
  `geoid_canonical_bytes_v2`, the `ck_place_geom_is_supported` CHECK),
  `packages/fao-geoid/src/fao_geoid/_identity.py` (`_canon_line`), `fao_geoid/_inputs._line`,
  `schemas/place.SupportedGeometry`, `models/place`, `repositories/place_repo._SUPPORTED_GEOM_TYPES`,
  and the line entries in `scripts/data/dedup_golden_vectors_v2.json`

## Context

ADR-005 kept lines out because nobody had asked for them and because it was not settled whether a
line and its reverse are the same place. The Forestry team now needs lines, and the questions are
answered:

- A line and its reverse get the same geoid.
- A closed line never shares a geoid with the polygon it encloses.
- Self-intersecting lines are accepted.

ADR-005 was a gate change, because recipe v1 worked on any geometry type. Recipe v2 has its own code
per type and rejected lines, so this one adds code to both implementations.

## Decision

**Two lines are the same when their snapped vertex sequences match, ignoring direction, and ignoring
the start vertex on closed lines.** The recipe stays `v2`; lines get two new type tags.

| Rule | Behaviour |
|---|---|
| Quantize | The existing 1e-7° lattice |
| Repeated points | Consecutive equal lattice points collapse, in a forward pass only |
| Too short | Fewer than 2 points left: rejected (`DegenerateGeometryError`, SQLSTATE `GD001`, HTTP 422) |
| Open line | Starts from the lexicographically smaller endpoint |
| Closed line (first lattice point = last) | Drop the closing point, take the smaller of the least rotations of the forward and the reversed sequence, append the closing point again |
| MultiLineString | Each member is canonicalized, then members are sorted by canonical bytes. Duplicates are kept and touching members are never merged. One bad member rejects the whole geometry |

```
LineString      = 0x02 0x05 || line
MultiLineString = 0x02 0x06 || int4 nlines || sorted lines
line            = int4 count || count × (int8 qx || int8 qy)      (closing vertex included)
```

Closure is decided after snapping, so a line whose ends are less than a lattice cell apart can be
closed. Validity is unchanged: `ST_IsValid` accepts a line that crosses itself.

### No existing geoid changes

Every type accepted before keeps its bytes. The golden corpus was regenerated without `--force`,
which refuses if a committed digest moved, and a migration test compares the hashes of points and
polygons before and after. Migration 0016 therefore writes no `dedup_recipe_stamp` row and does not
need an empty registry.

### Stricter than OGC `Equals`

OGC 06-103r4 §6.1.15.3 defines `a.Equals(b)` as `a ⊆ b ∧ b ⊆ a`: the same set of points. These pairs
are equal by that definition and still get different geoids:

1. A line with and without an extra collinear vertex. Polygons already behave this way.
2. A retraced line and a single pass: `A B A` and `A B`.
3. A line that touches itself, walked in a different order, such as a figure-eight with one loop
   flipped.
4. A line and the same line split into parts; a line and a MultiLineString holding only that line; a
   MultiLineString with and without a duplicate member.

A closed line and the polygon it encloses are different geometries under OGC as well: a closed curve
has an empty boundary and no area (§6.1.6.1).

### Stored direction

GeoID stores the vertex order it receives first. If someone then submits the reverse of a registered
line, they get the normal `201` with the existing geoid and no notice, and resolving it returns the
**first** submitter's direction. `properties` are never stored, so GeoID has no place for direction.
Keep flow, travel or survey direction in your own data, next to the geoid.

## Prior art (checked 2026-12-21)

- GEOS `normalize`, which Shapely, PostGIS, GDAL and DuckDB use, merges reversed lines and rotated
  closed lines and keeps the four cases above apart. JTS and NTS only handle reversal.
- GEOS starts a closed line at the *first* occurrence of its lowest vertex, so two listings of a line
  that visits that vertex twice can normalize differently (reproduced in Shapely 2.1.2 and DuckDB
  2.0.1). The least rotation used here does not; the vectors `line_closed_repeated_lowest` and
  `line_closed_repeated_lowest_rotated` pin it.
- No normal form we checked implements OGC `Equals`, which is a test between two geometries. BigQuery
  documents that its
  [`ST_EQUALS`](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/geography_functions)
  "isn't guaranteed to be a transitive function", so such a test cannot define an identifier.
- OGC 06-103r4 treats simplicity as its own property (`IsSimple`, §6.1.2.2; a curve is simple if it
  does not pass through the same point twice, §6.1.6.1). GEOS, JTS and PostGIS accept lines that are
  not simple as valid. SQL Server is stricter: a line that retraces itself is
  [not valid](https://learn.microsoft.com/en-us/sql/relational-databases/spatial/linestring) there.

## Rejected alternatives

- **Direction as part of identity.** Two surveys of one road would get two geoids.
- **A per-request flag for direction.** The geoid would depend on the request as well as the
  geometry, and offline and online values could differ.
- **Full OGC equality.** It needs noding and line merging, which brings back the engine dependence
  that ADR-007 removed.
- **Requiring `ST_IsSimple`.** It would reject real tracks that cross or retrace themselves.
- **Merging touching parts.** Where parts end can carry meaning, and the result is ambiguous when
  three parts meet.
- **A separate recipe version.** Nothing that had a geoid changes, so there is nothing to tell apart.

## Consequences

- Once a line is stored, migration 0016 cannot be downgraded: re-adding the old CHECK aborts on it.
- `fao-geoid` versions before line support reject lines in `mint` and in structured registration.
  They forward WKT unchecked, so a WKT line registers through them; the server computes the geoid.
- GeometryCollection, LinearRing, curves, Z or M ordinates and empty geometries stay rejected.
