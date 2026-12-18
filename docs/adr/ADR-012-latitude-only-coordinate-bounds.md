# ADR-012 — Bound latitude by the CRS area of use; leave longitude unchecked

- **Status:** Accepted — 2026-12-18
- **Extends:** [ADR-006](ADR-006-2d-only.md) (the geometry validator this changes),
  [ADR-007](ADR-007-identity-recipe-v2.md) (whose lattice assumed |lon| ≤ 180; amended),
  [ADR-011](ADR-011-python-client.md) (the `fao-geoid` client mirrors the server's input checks)
- **Implemented by:** migration `0014_lat_within_crs_area_of_use` (the `geoid_lat_within_area_of_use`
  function, the `ck_place_geom_lat_in_crs_area` CHECK and a deploy guard),
  `schemas/place._check_position` (the EPSG:4326 mirror and the lattice limit),
  `repositories/place_repo.geometry_invalid_reason` (the latitude 422 message),
  `services/registry_service` (the 22003 backstop), `fao_geoid/_inputs._position` (the client mirror)

## Context

A GAUL 2024 level-1 bulk ingest into production left two administrative units without a geoid. The
data owners confirmed both geometries are valid:

| `gaul1_code` | Unit | Rejected with | Cause |
|---|---|---|---|
| 4108 | Antarctica | 422 `coordinate out of bounds: lon=-180.000005437, …` | one vertex 5.437e-6° (about 0.6 m) west of -180 |
| 3995 | Northern Division, Fiji | 422 `coordinate out of bounds: lon=180.0000000000001, …` | 12 vertices at float noise past 180 |

Two more units from the same ingest, 3817 (Far Eastern Federal District, Russia) and 3317
(Vorarlberg, Austria), pass every geometry check and are out of scope here.

The rejection came from GeoID's own gate, `-180 ≤ lon ≤ 180` and `-90 ≤ lat ≤ 90` with no tolerance,
which ran in the request schema and in the `fao-geoid` client. Nothing else in the stack checks
ranges:

- `ST_IsValid` does not check coordinate ranges. GEOS `IsValidOp` only tests that each ordinate is
  finite
  ([source](https://github.com/libgeos/geos/blob/2c43533cc0b939e819b89ef52e5df601e743e937/src/operation/valid/IsValidOp.cpp#L52-L60)).
  `POINT(500 1000)` and a polygon at longitudes 540 to 541 are both "Valid Geometry".
- `ST_GeomFromGeoJSON` does no bounds check either. The PostGIS manual says that longitude and
  latitude stored as `geometry` "are interpreted in a plane".

So the ±180/±90 rule was a hardcoded policy with no standard tolerance behind it, and it rejected
real data that the GAUL team considers correct.

## Decision

1. **Latitude is bounded by the CRS's area of use, read from the EPSG/PROJ database.** PostGIS
   `postgis_srs(auth_name, auth_srid)` returns "the corners of the area of usage, point_sw and
   point_ne" ([docs](https://postgis.net/docs/postgis_srs.html), PostGIS 3.4+). For EPSG:4326 that
   is [-90, 90], inclusive. A CHECK cannot call a set-returning function, so migration 0014 wraps it
   in an IMMUTABLE SQL function, `geoid_lat_within_area_of_use(g)`. The function compares
   `ST_YMin`/`ST_YMax` with the corners. It is `COALESCE`d to false, because a CHECK passes on NULL
   and an unknown SRID or missing area of use must reject, not accept. The
   `ck_place_geom_lat_in_crs_area` CHECK on `place` is the authority.
2. **Longitude has no range check.** It is cyclic, so a vertex at 180.0000000000001 or
   -180.000005437 is stored exactly as submitted. GeoID never rewrites geometry.
3. **The request schema and the client mirror EPSG:4326's [-90, 90] as a fast-fail check**, the
   same layering GeoID already uses for supported types, emptiness and lattice degeneracy (a schema
   pre-check in front of a database rule). HTTP traffic hits the mirror first, so a bad latitude
   answers `422` on a single write and `schema_invalid` in bulk, and the client and server reject
   the same inputs. The database CHECK is the backstop for any write that bypasses the schema, and
   it reports its violation as a latitude error with the swapped-pair hint, never as "Valid
   Geometry".
4. **Non-finite coordinates stay rejected**, explicitly now, since the range check used to catch
   NaN by accident.
5. **The identity lattice limit is enforced before the recipe runs.** See Consequences.
6. **The migration refuses to run** unless `postgis_srs('EPSG','4326')` reports [-90, 90]. On a
   server without a usable `proj.db` the deploy fails at the migrate step instead of rejecting
   every write.

Everything else stays as it was: `ST_IsValid`, supported types, non-empty, 2D-only, lattice
degeneracy, the WKT text rules and the bulk caps.

## Standards

### What supported the old rule (±180 / ±90)

- **OGC JSON-FG 21-045r1**, §8.4.2, Requirement 8 `/req/core/geometry-wgs84`
  ([spec](https://docs.ogc.org/is/21-045r1/21-045r1.html)). The first element of each position
  "SHALL be between -180 and +180" and the second "SHALL be between -90 and +90". Conformance Test 11
  checks it with plain comparisons. This is the only normative range rule found. It does **not**
  bind GeoID, which implements RFC 7946 GeoJSON, not JSON-FG. If GeoID ever claims JSON-FG
  conformance, this decision has to be revisited.
- **OGC API – Features Part 1, 17-069r4**, §7.15.3, Requirement 24 `/req/core/fc-bbox-response` D
  ([spec](https://docs.ogc.org/is/17-069r4/17-069r4.html)): "The coordinate values SHALL be within
  the extent specified for the coordinate reference system." Its scope is the `bbox` **query
  parameter** of `GET /collections/{id}/items`, and GeoID no longer offers item listing. Abstract
  Test 19 has no step that checks this sentence.
- **The OGC CRS84 definition** (<http://www.opengis.net/def/crs/OGC/1.3/CRS84>) gives the domain of
  validity as west -180, east 180, south -90 and north 90. EPSG:4326 gives the same box.
- **ISO 19111 / OGC 18-005r5** ([spec](https://docs.ogc.org/as/18-005r5/18-005r5.html)) defines
  `domainOfValidity` as the "spatial and temporal extent in which this object is valid". That is
  usage metadata, not a rule for rejecting data.

### What supports the new rule (latitude bounded, longitude cyclic)

- **OGC API – Features Part 1**, §7.13.2: "since longitudes are cyclic (that is, -180° is equal to
  180°)".
- **ISO 19111 / OGC 18-005r5 axis attributes:** `minimumValue` / `maximumValue` ("minimum value
  normally allowed for this axis") with `rangeMeaning` = `exact` ("any value between and including
  minimumValue and maximumValue is valid") or `wraparound`. That is the standard's own model:
  latitude is `exact` and longitude is `wraparound`. EPSG and PROJ don't populate these attributes
  for EPSG:4326 (its WKT2 has no `AXISMINVALUE`, and `proj.db`'s `axis` table has no min/max
  columns), which is why the latitude bound comes from the area of use.
- **RFC 7946** ([spec](https://www.rfc-editor.org/rfc/rfc7946.html)):
  - §5.3: "Implementers MUST NOT use latitude values greater than 90 or less than -90 to imply an
    extent that is not a spherical cap." It is written about bounding boxes, but it is the RFC's
    only numeric bound, and it constrains latitude.
  - §3.1.1 and §4 give no numeric range for longitude.
  - §5.2 allows bounding boxes that cross the antimeridian; its Fiji example is
    `[177.0, -20.0, -178.0, -16.0]`.
- **OGC API – Features Part 4** (Create/Replace/Update/Delete,
  [draft](https://docs.ogc.org/DRAFTS/20-002r1.html)) sets no requirement on coordinate ranges,
  geometry validity or CRS extent for submitted features. A 422 appears only as "the submitted
  resource does not meet a semantic constraint". Part 2 (18-058r1) has none either.
- **PROJ** treats the two axes differently in the same way. `fwd_prepare` rejects latitude beyond
  ±90° plus `PJ_EPS_LAT` (1e-12 rad) with "Invalid latitude", but wraps longitude with `adjlon` and
  rejects it only above 10 rad (about 573°)
  ([source](https://github.com/OSGeo/PROJ/blob/be5018c6d56daa87d0e133a8beed556b5312a9f8/src/fwd.cpp#L41-L83)).

## Alternatives considered

- **Keep ±180 / ±90 (the old rule; JSON-FG Requirement 8).** Rejected: it leaves the GAUL units
  unmintable, and JSON-FG does not bind GeoID.
- **The CRS area of use for both axes.** It comes from a standard source, but for EPSG:4326 it is
  exactly ±180, so it still rejects both GAUL units. No standard defines a tolerance.
- **A tolerance plus snapping.** Libraries pick different tolerances (PostGIS `geography` 1e-10°,
  GDAL 1e-8, PROJ 1e-12 rad), and Antarctica needs about 1e-5°, so GeoID would be choosing a number
  of its own. Snapping also rewrites the geometry, and an identity service must not do that
  silently (the ADR-006 rationale).
- **Casting to `geography` and wrapping.** A `geography` cast never errors. It silently snaps
  overshoots within 1e-10° and wraps anything further with only a NOTICE. That turns Antarctica's
  -180.000005437 into 179.999994563 and flips the polygon.
- **Clamping on the client.** Clamping both units to ±180 keeps them valid, but it rewrites the
  submitted geometry and gives a geoid for a shape the caller never sent.
- **Prior art.** MongoDB `2dsphere`, Elasticsearch `geo_shape` and GDAL's RFC 7946 writer reject
  strictly. SQL Server `geography`, BigQuery `ST_GEOGPOINT` and S2 reject or clamp latitude but wrap
  longitude. GEOS, Shapely, GeoPandas, JTS and PostGIS `geometry` check no range at all. pyproj,
  GeoPandas and GDAL expose the area of use as metadata only. Bounding latitude while leaving
  longitude lenient is an established pattern; GeoID adopts it without the wrapping, because it
  never rewrites geometry.

## Consequences

- **(=) No existing identity changes.** The new rule is strictly looser than the old one, so every
  stored geometry already satisfies it (the CHECK is added `NOT VALID` and then validated). Only
  previously rejected inputs become mintable. The recipe, `_identity.py` and the golden vectors are
  untouched.
- **(+) The GAUL units mint**, single and bulk, and the geoid the server computes matches the one the
  Python client computes.
- **(−) One location can have more than one geoid.** `POINT(500 10)` and `POINT(140 10)` are the same
  position on the globe but mint `fceadc16-30ad-80e6-9c26-3406f7c872fc` and
  `2ba9a647-b68b-8710-a536-ddef56e1c0ac`. That is consistent with ADR-004: GeoID identifies the
  submitted geometry, not a location or a cell.
- **(−) Swapped-pair detection is weaker.** A swapped `[lat, lon]` pair is caught only when the
  value in the latitude slot is beyond ±90. The latitude message keeps the "GeoJSON is lon,lat —
  check for a swapped pair" hint.
- **(−) Collection extents can exceed ±180.** `GET /collections/{id}` reports the raw `ST_Extent`
  of the stored geometry, so a collection holding the Fiji unit reports a bbox reaching just past
  180, and one holding `POINT(500 10)` reports 500.
- **(=) The int64 lattice is the one real limit on longitude.** The recipe stores `round(c × 1e7)` as
  int64, and ADR-007's `|lon|·1e7 ≤ 1.8e9` no longer holds. Past |c| ≈ 9.22e11 the Python recipe
  raises `struct.error` and the SQL `geoid_quantize_v2` raises SQLSTATE 22003 (`bigint out of
  range`). Both would have surfaced as 500s. The schema and the client reject such a coordinate first
  with a 422 that names the identity lattice, and the service maps a 22003 from a schema-bypassing
  write to the same 422 (a single `invalid_geometry` row in bulk). The check compares the scaled
  float, so even `1e305` (whose product overflows to infinity) gets the 422.
- **(=) IMMUTABLE is nominal.** `geoid_lat_within_area_of_use` reads `proj.db`, whose answer could in
  principle change after a PROJ or EPSG upgrade. For EPSG:4326, whose area of use is "World", that
  has no practical effect.
- **(−) The deploy depends on PROJ data.** The migration refuses to run where
  `postgis_srs('EPSG','4326')` does not report [-90, 90].

## Examples

Results of the latitude check (`ST_YMin`/`ST_YMax` against `postgis_srs`):

| Input | Result |
|---|---|
| Fiji-like ring with vertices at `180.0000000000001` | accepted |
| Antarctica-like ring with a vertex at `-180.000005437` | accepted |
| `POINT(180 -90)` | accepted (inclusive) |
| `POINT(500 10)` | accepted (wrapped longitude; a geoid of its own) |
| `POINT(500 1000)` | rejected (latitude) |
| swapped pair `[30, 120]` | rejected (latitude) |
| latitude `±90.0000000001` | rejected (latitude) |
| `POINT(1e12 0)`, `POINT(1e305 0)` | rejected (identity lattice limit) |
| NaN or infinite ordinate | rejected (non-finite) |
