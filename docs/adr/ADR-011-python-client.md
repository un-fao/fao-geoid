# ADR-011 — One frozen identity implementation, shared by the server and the `fao-geoid` package

- **Status:** Accepted
- **Supersedes:** [ADR-007](ADR-007-identity-recipe-v2.md) **in part**: the "a future change is
  another identity-version event" path no longer applies to the public entry points (see §3)
- **Extends:** [ADR-009](ADR-009-idempotent-mint-and-narrowed-public-surface.md) (the idempotent
  mint is what makes client retries safe)
- **Implemented by:** `packages/fao-geoid/src/fao_geoid/_identity.py` (the recipe),
  `_inputs.py`, `_mint.py` and `_client.py` (the package API),
  `src/geoid/domain/geometry_identity.py` and `src/geoid/domain/identifiers.py` (re-exports),
  `packages/fao-geoid/tests/test_freeze.py` (digest pin), `.gitattributes` (line endings)

## Context

A geoid is a pure function of its geometry (ADR-007). Users want to compute it offline, without
a network call and without registering anything, then resolve or register through the API when
they choose to. That only works if the offline value and the server's value can never differ:
against any server on recipe v2 (migration 0008 and later), the same geometry has to give the
same geoid whatever the package version, server release, platform or Python version, and a
geometry→geoid pair can never change once issued.

The pure-Python recipe already used only the standard library, so it could be shipped as is.

## Decision

### 1. One implementation, installed by both sides

The v2 recipe and `geoid_from_geom_hash` live in `fao_geoid/_identity.py`, a uv workspace member
the server depends on. The server modules re-export it, so no second Python copy exists. The
package never talks to the database: registering and resolving go through the public HTTP API,
and the server keeps validation, dedup, the authoritative SQL hash, provenance and the commit.

### 2. An independent oracle

The SQL twin (`geoid_geom_hash_v2`) is a separate implementation and stays authoritative. The
golden-vector corpus pins both against each other, and a seeded differential test compares them
byte for byte on generated geometries.

### 3. v2 is permanent for every existing entry point

`fao_geoid.mint` and `mint_many`, and the server's `POST /items`, `POST /items/bulk` and resolvers,
are bound to recipe v2 forever. No release of the package or the server changes the geoid these
return for a geometry. A future recipe, if one is ever needed, has to be opt-in (a new keyword or
namespace, or a new route) and has to keep every v2 geoid resolvable; it can never replace the
default. The pinned UUIDs (the unit square and the corpus) are compatibility tests for this.

### 4. The file is frozen, and a test enforces it

A unit test pins the sha256 of `_identity.py`'s bytes. Ruff excludes the file, and
`.gitattributes` keeps it LF so Windows checkouts hash the same bytes. Any edit, including a
reformat or an optimization, fails CI with a message that points here. The recipe relies only on
what the language specifies: one IEEE-754 binary64 multiply, round-half-even, arbitrary-precision
integers, big-endian `struct` and `hashlib.sha256`. No third-party library touches the identity
bytes.

Two kinds of edit are allowed. Both update the pin in the same change, and both need the corpus to
regenerate without `--force` and the differential test to pass:

- a speedup that keeps every byte of the output identical;
- support for a geometry type the recipe rejected until then. It may add functions, type tags and
  branches, but changes no existing line of code. LineString and MultiLineString were added this way
  ([ADR-013](ADR-013-line-geometries.md)).

### 5. The package API

Offline, `mint(value)` returns a `UUID` and `mint_many(values)` a list of them. Online,
`Client(base_url)` has `resolve`, `resolve_many`, `register` and `register_many`. The shape
follows three rules:

1. A function's output type never depends on whether it was given one input or many. A GeoJSON
   geometry and a FeatureCollection are both dicts, so letting the output follow the input (the
   array-library convention) would make the return type depend on a dict's contents. The one
   explicit switch is `resolve(..., format="wkt")`, which returns WKT text instead of a Feature.
2. Single and batch are separate functions, named with a `_many` suffix. The remote contracts
   differ: a single registration answers 201 and a single resolve raises on 404, while the bulk
   routes answer 200 with partial results.
3. `mint_many` and `register_many` accept any collection of geometries: an iterable, a
   FeatureCollection dict, or an object whose `__geo_interface__` is a FeatureCollection.
   `resolve_many` takes an iterable of UUIDs or UUID strings.

`register` is OGC API Features Part 4's Create, `resolve` the durable resolver of ADR-009,
`check_valid` OGC Simple Features `isValid`, and `errors="raise"|"coerce"` follows pandas.

The client sends two wire shapes only: `{type: "Feature", geometry: <WKT text>, id?}`, with the
text forwarded verbatim, or `{type: "Feature", geometry: {type, coordinates}, id?}`. The
geometry and Feature id of a structured input pass the same structural checks as the server
schema before they are sent (a parity test holds the two together); other Feature members are
dropped; registration leaves topology to the database, and
`mint(g, check_valid=True)` is the separate offline check. Batches go in sequential chunks;
transport errors and 429/502/503/504 are retried, which is safe because the mint is idempotent.
An `APIError` or `TransportError` from a batch request reports the input offset of the failed
chunk and the merged results of the chunks before it, whose accepted registrations are
committed.

Left out of the first version: managed collections and tokens, concurrent chunks, streaming
batch results, and an async client. Each can be added without changing what exists.

## Consequences

- Speedups that keep the bytes identical (array packing, fused loops) are deferred. Making one
  means a deliberate digest bump, backed by the differential test passing.
- The linear least rotation is done (2026-12-21, migration 0015). A ring whose lowest vertex
  repeats used to compare every tied start in full, which is quadratic and reachable by an
  anonymous request. Both implementations now find the start in linear time. No geoid changed: the
  corpus was extended with a ring that reaches this code before the change and regenerated
  byte-identical after it, and the migration recomputes every stored hash and rolls back on a
  difference.
- Precision loss before minting (float32, rounding, the 9-decimal GeoJSON a resolver returns)
  changes a geoid only when it moves a coordinate across a lattice rounding boundary. The
  registered geoid is the reference; keep the original coordinates.
