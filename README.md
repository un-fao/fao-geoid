# GeoID

Anonymous, persistent identifiers for geospatial geometries.

[![PyPI](https://img.shields.io/pypi/v/fao-geoid)](https://pypi.org/project/fao-geoid/)
[![Python ≥ 3.11](https://img.shields.io/badge/python-%E2%89%A53.11-blue.svg)](pyproject.toml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![DPG Badge](https://img.shields.io/badge/Verified-DPG-3333AB?logo=data:image/svg%2bxml;base64,PHN2ZyB3aWR0aD0iMzEiIGhlaWdodD0iMzMiIHZpZXdCb3g9IjAgMCAzMSAzMyIgZmlsbD0ibm9uZSIgeG1sbnM9Imh0dHA6Ly93d3cudzMub3JnLzIwMDAvc3ZnIj4KPHBhdGggZD0iTTE0LjIwMDggMjEuMzY3OEwxMC4xNzM2IDE4LjAxMjRMMTEuNTIxOSAxNi40MDAzTDEzLjk5MjggMTguNDU5TDE5LjYyNjkgMTIuMjExMUwyMS4xOTA5IDEzLjYxNkwxNC4yMDA4IDIxLjM2NzhaTTI0LjYyNDEgOS4zNTEyN0wyNC44MDcxIDMuMDcyOTdMMTguODgxIDUuMTg2NjJMMTUuMzMxNCAtMi4zMzA4MmUtMDVMMTEuNzgyMSA1LjE4NjYyTDUuODU2MDEgMy4wNzI5N0w2LjAzOTA2IDkuMzUxMjdMMCAxMS4xMTc3TDMuODQ1MjEgMTYuMDg5NUwwIDIxLjA2MTJMNi4wMzkwNiAyMi44Mjc3TDUuODU2MDEgMjkuMTA2TDExLjc4MjEgMjYuOTkyM0wxNS4zMzE0IDMyLjE3OUwxOC44ODEgMjYuOTkyM0wyNC44MDcxIDI5LjEwNkwyNC42MjQxIDIyLjgyNzdMMzAuNjYzMSAyMS4wNjEyTDI2LjgxNzYgMTYuMDg5NUwzMC42NjMxIDExLjExNzdMMjQuNjI0MSA5LjM1MTI3WiIgZmlsbD0id2hpdGUiLz4KPC9zdmc+Cg==)](https://digitalpublicgoods.net/r/geoid)

A **geoid** is an immutable UUID derived from the geometry itself, so the same shape always yields
the same identifier on any deployment. GeoID is a Python service built with FastAPI, backed by
PostgreSQL with PostGIS, and distributed as a single Docker image.

Developed by FAO under the [Open Foris Initiative](https://openforis.org).

## Why GeoID

- **Deterministic** — the geoid is a content-addressed UUIDv8 (RFC 9562) computed from the
  canonical geometry, not a random or sequential id.
- **Idempotent** — re-submitting a geometry returns the same geoid with the same `201`; nothing is
  written twice.
- **Immutable** — records are insert-only. Corrections mint a new geoid; old ones resolve forever.
- **Anonymous** — minting and resolving need no account.
- **Standards-based** — GeoJSON (RFC 7946) in and out, WKT accepted, OGC API Features conventions.
- **Self-hostable** — environment-driven configuration; it needs PostgreSQL + PostGIS and,
  outside `development` mode, an OIDC provider.

## API

| Operation | Route | Returns |
|---|---|---|
| Mint | `POST /items` | `201` + `{geoid, uri, external_id}`, `Location` header |
| Bulk mint | `POST /items/bulk` | `200` + per-feature report |
| Resolve | `GET /{geoid}` | GeoJSON Feature, or WKT with `?format=wkt` |
| Bulk resolve | `POST /bulk_resolve` | `200` + GeoJSON FeatureCollection and `not_found` |

Interactive docs live at `/docs` on a running instance. The examples below assume
`http://localhost:8000` (see [Quickstart](#quickstart)).

If the database has no free connections, is restarting, or cancels a request to end a deadlock, the
API answers `503` with a `Retry-After` header. Wait that many seconds and send the request again.
Reads and uploads are safe to repeat. Before repeating a change to a collection or a grant, check
whether the first request went through. `/health` also answers `503` when it cannot reach the
database, but sends `Retry-After` only when a short wait is likely to help.

### Mint

```bash
curl -si http://localhost:8000/items -H 'Content-Type: application/json' -d '{
  "type": "Feature", "id": "my-plot-001",
  "geometry": {"type": "Polygon", "coordinates": [[
    [12.3456789, 45.6789012], [12.456789, 45.6789012], [12.456789, 45.7890123],
    [12.3456789, 45.7890123], [12.3456789, 45.6789012]]]}
}'
```

```
HTTP/1.1 201 Created
Location: http://localhost:8000/e4b1a65e-a0cf-8738-a6c2-3c3b4250b0af

{"geoid":"e4b1a65e-a0cf-8738-a6c2-3c3b4250b0af","uri":"http://localhost:8000/e4b1a65e-a0cf-8738-a6c2-3c3b4250b0af","external_id":"my-plot-001"}
```

Run it again: same status, same body, no second row.

### Resolve

```bash
curl -s http://localhost:8000/e4b1a65e-a0cf-8738-a6c2-3c3b4250b0af
```

```json
{"type": "Feature", "id": "e4b1a65e-a0cf-8738-a6c2-3c3b4250b0af",
 "geometry": {"type": "Polygon", "coordinates": [[[12.3456789, 45.6789012], "…"]]},
 "properties": {"geoid": "e4b1a65e-a0cf-8738-a6c2-3c3b4250b0af", "uri": "http://localhost:8000/e4b1a65e-a0cf-8738-a6c2-3c3b4250b0af"},
 "links": [{"rel": "self", "type": "application/geo+json", "href": "…"}, {"rel": "alternate", "type": "text/plain", "href": "…?f=wkt"}]}
```

Append `?format=wkt` to get the geometry as bare `text/plain` WKT.
Without `?format=` or `?f=`, an `Accept` header that names `text/plain` also selects WKT. It
does not if `text/plain` has weight 0, or if `application/json` or `application/geo+json` has a
higher weight, or the same weight and comes first. A malformed header that names `text/plain`
always selects WKT.

### Bulk mint

Submit a GeoJSON FeatureCollection. Features are processed in order within the request, each one
minted or matched to its existing geoid exactly as a single mint would be. The response is a `200`
with a per-feature report: one bad feature does not sink the batch (partial success), and identical
geometries within a batch all receive the same geoid. There are two exceptions, which refuse the
whole batch with `422`: an entry in `features` that is not a JSON object, and an otherwise valid
feature whose `id` is not storable text (a NUL byte or an unpaired surrogate). The FAO-hosted
instance accepts up to 4,000 features per request; a self-hosted instance defaults to 1,000
(`GEOID_BULK_MAX_FEATURES`). Larger requests are refused with `413`, never truncated. Once a request
has spent 120 seconds storing features (`GEOID_BULK_TIME_LIMIT_MS`), the remaining ones are not
checked or stored; they are listed in `rejected` with the reason `time_limit`, so send those again.
Processing time grows with batch size, so keep the client timeout generous for large batches. A
received report means the accepted features are stored. After a timeout or disconnect the outcome is
unknown; submitting the batch again is safe and returns the same geoids. An asynchronous,
storage-based ingestion path for very large datasets (upload a file, then poll a job) is planned but
not available yet.

```bash
curl -s http://localhost:8000/items/bulk -H 'Content-Type: application/json' -d '{
  "type": "FeatureCollection", "features": [
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [12.4, 45.7]}},
    {"type": "Feature", "geometry": {"type": "GeometryCollection", "geometries": []}}
  ]
}'
```

```json
{
  "summary": {"received": 2, "accepted": 1, "rejected": 1},
  "accepted": [{"index": 0, "geoid": "…", "uri": "…", "external_id": null}],
  "rejected": [{"index": 1, "reason": "schema_invalid", "detail": "…", "external_id": null}]
}
```

### Bulk resolve

Submit a list of geoids and get one GeoJSON FeatureCollection back. Each found geoid appears once,
in the order first requested, with the same body `GET /{geoid}` returns; ids that resolve to
nothing are listed in `not_found`. The response is always `200`. A malformed id or an empty list
is refused with `422`. The FAO-hosted instance accepts up to 4,000 geoids per request; a
self-hosted instance defaults to 1,000 (`GEOID_BULK_RESOLVE_MAX_GEOIDS`), and larger requests are
refused with `413`.

```bash
curl -s http://localhost:8000/bulk_resolve -H 'Content-Type: application/json' -d '{
  "geoids": ["e4b1a65e-a0cf-8738-a6c2-3c3b4250b0af", "00000000-0000-8000-8000-000000000000"]
}'
```

```json
{"type": "FeatureCollection",
 "features": [{"type": "Feature", "id": "e4b1a65e-a0cf-8738-a6c2-3c3b4250b0af", "…": "…"}],
 "not_found": ["00000000-0000-8000-8000-000000000000"]}
```

### What is accepted

- Geometry types `Point`, `MultiPoint`, `LineString`, `MultiLineString`, `Polygon`, `MultiPolygon`;
  collections are rejected. Lines may cross themselves; polygons may not.
- WGS 84 longitude/latitude, 2D only. Any Z ordinate is rejected.
- Latitude must lie within [-90, 90], the EPSG:4326 area of use. Longitude has no range check,
  so a vertex that overshoots ±180 is stored as submitted
  ([ADR-012](docs/adr/ADR-012-latitude-only-coordinate-bounds.md)).
- `geometry` as a GeoJSON object or as a WKT string holding one complete ASCII geometry, with
  only spaces, tabs or line breaks after it. Coordinates are decimal numbers.
- The Feature `id`, if present, is stored as `external_id` and echoed back. If the geometry already
  has a geoid, the `id` is echoed but not stored. A managed collection keeps its stored ids unique
  in an index, so it refuses a new one too long for that index: from about 2.7 kB, or more if the
  text compresses well.
- `properties` are accepted but never stored.
- Invalid or degenerate geometry answers `422`. Nothing is auto-repaired.

## How identity works

The geoid is a pure function of the geometry. Each coordinate is snapped to a 1e-7° lattice
(about 1 cm) as an integer; rings, lines and parts are normalised (orientation, start vertex, part
order); the result is serialised and hashed with SHA-256; the first 128 bits are stamped as a UUIDv8.

- **Exact match, not proximity.** Two shapes get one geoid only if they land on the same lattice
  cells. Nearby shapes are different places.
- **Lines have no direction.** A line and its reverse get one geoid, and so do two listings of a
  closed line that start at different vertices. Resolving returns the vertex order that was submitted
  first, with no notice to whoever submits the reverse later, so keep flow, travel or survey
  direction in your own data. A closed line and the polygon it encloses are different places. So are
  a line and the same line with an extra vertex, a retraced stretch, or split into parts. A vertex
  that lands on the same lattice cell as the one before it does not count
  ([ADR-013](docs/adr/ADR-013-line-geometries.md)).
- **Engine-independent.** The canonical form uses integer arithmetic only, so it is identical on
  every PostGIS build.
- **Implemented in SQL, mirrored in Python.** The database computes the geoid; the pure-Python
  reference in `packages/fao-geoid/src/fao_geoid/_identity.py` (frozen, shared with the
  `fao-geoid` package) is pinned to it by golden vectors in the test suite.
- **Pinned example.** The unit square `(0 0, 1 0, 1 1, 0 1)` always mints
  `169dc6c3-af8c-80d4-a0b3-436d1bbbde86`.

Design records: [ADR-004](docs/adr/ADR-004-deterministic-geoid.md),
[ADR-007](docs/adr/ADR-007-identity-recipe-v2.md), [ADR-009](docs/adr/ADR-009-idempotent-mint-and-narrowed-public-surface.md),
[ADR-010](docs/adr/ADR-010-bulk-resolve.md), [ADR-011](docs/adr/ADR-011-python-client.md),
[ADR-012](docs/adr/ADR-012-latitude-only-coordinate-bounds.md),
[ADR-013](docs/adr/ADR-013-line-geometries.md).

## Python package

[`fao-geoid`](packages/fao-geoid/README.md) computes geoids offline with the same code the server
runs, and resolves or registers them through this API:

```python
from fao_geoid import Client, mint

point = {"type": "Point", "coordinates": [12.5, 41.9]}
geoid = mint(point)  # offline, nothing sent
with Client("https://example.org/geoid") as client:
    result = client.register(point)
assert result["geoid"] == str(geoid)
```

## Quickstart

Prerequisites: Docker, and [uv](https://docs.astral.sh/uv/) for the development loop.

**Whole stack** (PostGIS, migrations, then the API on port 8000):

```bash
docker compose up --build
```

**Development loop** (database in Docker, API on the host with autoreload):

```bash
docker compose up -d db
uv sync
cp .env.example .env                 # GEOID_DATABASE_URL, GEOID_BASE_URL
uv run geoid migrate
uv run uvicorn geoid.main:app --reload
```

Open `http://localhost:8000/docs`. If host port 5432 is taken, use
`GEOID_DB_PORT=5433 docker compose up -d db` and change the port in `GEOID_DATABASE_URL` in `.env`.

**Sample data:** `uv run python scripts/seed_samples.py` mints the plots in `samples/`, then shows
an idempotent repeat, a rejected self-intersecting polygon, and a resolve. See
[`samples/README.md`](samples/README.md).

## Configuration

All settings are environment variables prefixed `GEOID_`; [`.env.example`](.env.example) documents
every one. The ones that matter for a deployment:

| Variable | Purpose |
|---|---|
| `GEOID_DATABASE_URL` | asyncpg SQLAlchemy URL of the PostGIS database |
| `GEOID_BASE_URL` | Public origin used in minted URIs and links |
| `GEOID_ROOT_PATH` | Sub-path the API is mounted under behind a proxy (e.g. `/geoid`) |
| `GEOID_ENVIRONMENT` | `development` (default), `review` or `production`; `review` also lists the collection, grant, external-id and admin routes in `/docs` |
| `GEOID_PUBLIC_COLLECTION` | Slug of the collection that receives public mints |
| `GEOID_INSTANCE_ID` | This instance's id, recorded in provenance |
| `GEOID_BULK_MAX_FEATURES` | Cap per bulk request (default 1000); over it → `413` |
| `GEOID_BULK_TIME_LIMIT_MS` | Time one bulk request may spend storing features (default 120000, `0` disables); the remaining ones are rejected with `time_limit` |
| `GEOID_BULK_RESOLVE_MAX_GEOIDS` | Cap on geoids per `POST /bulk_resolve` (default 1000); over it → `413` |
| `GEOID_OIDC_ISSUER`, `GEOID_OIDC_JWKS_URL` | OIDC provider; required outside `development`. Per-collection grants match the token's `email` only when its `email_verified` claim is the JSON boolean `true` |

## Deployment

One image, two entrypoints: `geoid migrate` (apply schema migrations) and `geoid web` (serve).
Run migrate to completion before starting web. Both read a `.env` in the current folder; if
there is none, migrate reads the one next to `alembic.ini`. Environment variables win over either
file. Behind a reverse proxy, set `GEOID_ROOT_PATH` to
the mounted prefix and have the proxy strip it before forwarding.

Sizing: bulk minting is synchronous, capped by `GEOID_BULK_MAX_FEATURES` (default 1,000). Raise it
together with the server request timeout and memory; the FAO-hosted instance runs 4,000 with a
600 s request timeout. A resolve, single or bulk, is one indexed query; a bulk resolve's response
grows with the geometries it returns, so keep `GEOID_BULK_RESOLVE_MAX_GEOIDS` within the response
size your server or proxy allows.

## Project layout

```
src/geoid/{api,services,repositories,models,schemas}   routers → logic → SQL → ORM; DTOs
src/geoid/domain/     pure logic: identifiers, geometry codecs (identity re-exported)
packages/fao-geoid/   the fao-geoid package: frozen identity recipe, mint, API client
migrations/           Alembic: schema, triggers, identity SQL (the source of truth)
scripts/              seed, smoke test, golden-vector check
samples/              example GeoJSON
tests/                unit + integration (testcontainers PostGIS)
docs/adr/             architecture decision records
```

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

Apache-2.0 — see [`LICENSE`](LICENSE).
