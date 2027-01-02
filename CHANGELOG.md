# Changelog

All notable changes to GeoID are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.14.4] - 2027-01-02

Simpler and slightly faster request code. Valid requests get the same geoids,
bodies and headers as before, apart from the new time limit below and the
version number in `/health`, `openapi.json` and the ETags. There is no migration.

### Added
- A time limit for bulk uploads. Once the inserts of an upload have taken 120
  seconds, the features not yet processed are listed in `rejected` with the new
  reason `time_limit`. Send those again: the finished ones are stored.
  `GEOID_BULK_TIME_LIMIT_MS` changes the limit, and `0` turns it off.

### Changed
- Uploads build the insert statement once and check a valid geometry only
  against the type it names. Resolving by geoid reads only what it returns.
- A MultiPolygon whose polygon has no rings is still refused with `422`. The
  message now says `polygon has no rings`.
- Each bulk upload that answers with a report logs one INFO line with its row
  counts and the time spent on validation and SQL.
- An inconsistent registry found by a single upload logs one error line instead
  of two.

## [0.14.3] - 2027-01-02

Less code, and no change for callers of the API: every answer stays the same
apart from the version number in `/health`, `openapi.json` and the ETags. There
is no migration.

### Changed
- `alembic revision --autogenerate` is refused. Most tables no longer have a
  model, so it would propose to drop them. `alembic upgrade`, offline SQL and
  `geoid migrate` work as before.
- The image no longer presets `PORT` and `HOST`. The server uses 8000 and
  0.0.0.0 when they are not set, and still reads them when they are.
- A dry run of `bootstrap_db.py` lists only the steps that would run. The
  operator scripts keep their options and exit codes, and some of their
  messages are shorter.

### Removed
- The `geoalchemy2` dependency, and code that nothing used.

## [0.14.2] - 2027-01-02

One fix for clients that ask for JSON first. Every other request gets the same
answer as before, apart from the version number in `/health`, `openapi.json`
and the ETags. There is no migration.

### Fixed
- A client that ranks JSON above plain text now gets GeoJSON when it resolves a
  place by geoid or by external id. Any `Accept` header that mentioned
  `text/plain` used to select WKT, so the default header of axios
  (`application/json, text/plain, */*`) returned WKT. GeoJSON now wins when a
  JSON type has a higher weight than `text/plain`, or the same weight and comes
  first. It also wins when `text/plain` has weight 0. `text/plain` alone or
  listed first still gives WKT, and `?format=` and `?f=` still override the
  header. If you sent such a header and want WKT, add `?format=wkt`.

## [0.14.1] - 2027-01-02

A release of fixes. Valid requests get the same geoids, bodies and headers as
before. Only the version number changes, in `/health`, `openapi.json` and the
ETags. There is no migration.

### Security
- A grant now works only for the first account that uses it. Two accounts with
  the same verified email could both use an unclaimed grant when their first
  requests overlapped. The second one now gets nothing from the grant. A grant
  that is demoted during its first use gives only its new role, and a revoked
  one gives none.
- A collection always keeps an owner. Revoking or demoting two owners at the
  same moment could leave none. The second request now gets `409`, or `403` if
  its caller has just lost the owner role.
- `bootstrap_db.py` and `dedup_vectors.py` no longer print any part of a
  password from a connection string. They refuse a URL whose password holds a
  raw `@` or `/`, and explain how to escape it.

### Fixed
- While the database starts, stops or refuses connections, or when a
  connection is lost, requests answer `503` with `Retry-After: 5` instead of
  `500`. So does the upload that the database cancels when two bulk uploads
  deadlock. Sending the same upload again is safe. An instance that starts at
  such a moment no longer crashes, `/health` answers `503`, and shutdown no
  longer waits for a silent connection.
- Input that JSON or the database cannot carry answers `422` instead of `500`:
  `NaN`, an infinity, a broken Unicode character, or a feature `id` too long
  for the index of a managed collection. A bulk upload rejects only the row
  with the long `id`.
- The bulk report describes the geometry type that was sent, not always
  `Point`.
- `geoid migrate` and `alembic` work from any folder and name each migration
  on stderr. Without a `.env` in the current folder, the one next to
  `alembic.ini` applies. A public collection name set there reaches migration
  0012, and an invalid name stops the run.
- `alembic upgrade --sql` across migration 0012 stops with a clear message
  before it writes any SQL.
- `bootstrap_db.py` accepts `?ssl=require` and a space in a password. It
  refuses an application URL with `?user=`, `?database=` or a repeated
  `?password=`.
- `dedup_vectors.py --generate` refuses to replace a fixture that it cannot
  read or that holds vectors the corpus lost, unless `--force` is given.
  `--check` exits with 2 when it cannot parse the connection string.
- The compose health check no longer passes while the database image is still
  setting itself up.

### Changed
- Deploys run one at a time per environment, and the migrate job gets the name
  of the public collection. Local notes and caches stay out of an image built
  from a working folder.
- Log lines: failed connections and lost transactions log one line without the
  SQL, and the lines about a full server or connection pool name the route
  instead of the path.
- `fao-geoid` 0.3.1 documents timeouts and batching. Errors from batch calls
  keep their original cause.

## [0.14.0] - 2026-12-21

### Added
- `LineString` and `MultiLineString` geometries mint, dedup, resolve and
  bulk-load like the other types. ADR-013 records the identity rule: two lines
  are the same when their snapped vertices match, ignoring direction, and
  ignoring the start vertex on closed lines. A closed line and the polygon it
  encloses have different geoids. Lines may cross themselves.
- Migration `0016_support_line_geometries` adds lines to the SQL recipe and to
  the `ck_place_geom_is_supported` CHECK. No existing geoid changes. Its
  downgrade aborts once a line is stored.
- `fao-geoid` 0.3.0 mints lines offline. Version 0.2.0 rejects GeoJSON lines
  before sending them, but its WKT lines register.

### Notes
- GeoID keeps the vertex order it receives first. Registering the reverse of a
  stored line answers `201` with the existing geoid, and resolving it returns
  the first submitter's direction. Keep flow, travel or survey direction in
  your own data.

## [0.13.1] - 2026-12-21

### Fixed
- When a polygon ring visits its lowest vertex more than once, the point where
  hashing starts is now found in linear time. The time used to grow with the
  square of the ring length, and an anonymous request could reach it. No
  existing geoid changes.

### Added
- Migration `0015_linear_ring_start` replaces the ring-start search in SQL. It
  ends by recomputing the hash of every registered geometry, and rolls back if
  any of them would change, so its run time grows with the registry.

## [0.13.0] - 2026-12-18

### Changed
- Longitude is no longer range-checked. Latitude must lie within the CRS area
  of use, which is [-90, 90] for EPSG:4326, and a vertex that overshoots ±180
  is stored as submitted. GAUL 2024 units with vertices at
  `180.0000000000001` (Fiji) or `-180.000005437` (Antarctica) now mint. No
  existing geoid changes. ADR-012 records the decision and the standards
  behind it.
- An out-of-range latitude answers `422` with `latitude out of range …
  GeoJSON is lon,lat — check for a swapped pair`, replacing the old
  `coordinate out of bounds` message. A NaN or infinite coordinate, and a
  longitude too large for the identity lattice (about 9.2e11 degrees), also
  answer `422`.
- A collection's reported extent can now reach past ±180, because it is the
  stored geometry's extent.
- `fao-geoid` 0.2.0 applies the same rule offline. Version 0.1.0 still rejects
  longitudes past ±180 before sending them.

### Added
- Migration `0014_lat_within_crs_area_of_use` adds the
  `ck_place_geom_lat_in_crs_area` CHECK, which reads the area of use from the
  EPSG/PROJ data through PostGIS `postgis_srs`. The migration refuses to run
  where `postgis_srs('EPSG','4326')` does not report [-90, 90].

## [0.12.3] - 2026-12-02

### Fixed
- When every pooled database connection stays busy past the pool timeout,
  routes answer `503` with `Retry-After: 5` instead of a `500` with a
  traceback. The body matches the no-free-slots `503`, and the pool figures go
  only to the server log.
- `GET /health` returns its documented health body (`status`, `db`,
  `version`, `detail`) when the database has no free connections, and adds
  `Retry-After: 5`. An unreachable database still answers `503` without the
  header.
- An instance that starts while the database has no free connections now
  skips the startup bootstrap and serves requests instead of failing to start.

## [0.12.2] - 2026-12-02

### Fixed
- When the database has no free connection slots, every route answers `503`
  with `Retry-After: 5` instead of a `500`. The body carries no database
  detail, and the server logs one ERROR line without a traceback. The
  `fao-geoid` client already retries `503` and honours `Retry-After`.

## [0.12.1] - 2026-12-02

### Changed
- Minting computes each geometry's hash once instead of twice, for single,
  bulk and collection-scoped writes. In a local benchmark a 4,000-feature bulk
  request dropped from 7.75 s to 6.20 s. No geoid changes.

## [0.12.0] - 2026-12-01

### Added
- **The `fao-geoid` Python package**, published on PyPI as 0.1.0. `mint()` and
  `mint_many()` compute geoids offline with the same identity code the server
  runs, and `Client` resolves and registers through the public API. The core
  install has no dependencies; `[http]` adds the client and `[geometry]` adds
  offline WKT and `check_valid=True`. ADR-011 records the design. Pushing a
  `client-vX.Y.Z` tag publishes it through TestPyPI to PyPI after a reviewer
  approves.

### Changed
- `POST /items` and `POST /items/bulk` commit before they reply. A received
  `201` or `200` now means the write is stored, and a failed commit answers
  `5xx`. After a timeout or disconnect the outcome is unknown, and resubmitting
  is safe because minting is idempotent.
- The identity recipe now lives in the `fao-geoid` workspace package, and the
  server imports it from there. No geoid changes.
- Catalog, collection and grant rows get `uuid4` primary keys instead of
  time-ordered ones. These ids are internal; the API is unchanged.
- The minimum shapely version is 2.1.
- A bearer token whose `kid` matches no usable key, or that has no `kid`, is
  logged at WARNING as a rejected token instead of as an `OIDC JWKS failure`
  ERROR, so callers can no longer flood ERROR-based alerting. A signing key the
  realm advertises but that cannot be used logs an ERROR when the key set is
  fetched.

### Fixed
- WKT that GEOS would misread now answers `422` (`schema_invalid` on a bulk
  row) instead of minting the wrong geoid or failing with `500`. This covers
  misspelled or curved type names, Z or M coordinates (including NaN
  altitudes), empty members, non-numeric or non-finite coordinates, control
  characters, unbalanced parentheses and trailing text.
- A MultiPolygon with an empty member answers `422` instead of reaching the
  database.
- A JWKS endpoint that returns something unusable (an HTML page, a malformed
  or empty key set, a connection reset) and a token whose `kid` names a key of
  another algorithm now get the standard `401` instead of a `500`.
- A non-string `email` claim is treated as absent instead of failing with a
  `500`.
- `scripts/bootstrap_db.py --skip-seed` no longer requires the OIDC settings.
- `scripts/bootstrap_db.py` exits before touching the database when `.env` and
  the migration or seed step would create different public collections.

### Security
- A signing key removed from the realm's JWKS stops validating tokens within
  five minutes, when the key-set cache expires. Before, it stayed valid until
  the process restarted.
- A token with an empty `sub` is rejected with `401`.
- Per-collection grants match a token's email only when `email_verified` is the
  JSON boolean `true`. The string `"true"` no longer counts.
- A caller-supplied `kid` can no longer add forged lines to the
  `OIDC JWKS failure` log.
- Settings validation errors no longer echo their input, which could show part
  of the database URL.

### Removed
- `GEOID_DEDUP_GRID_DEFAULT`, which nothing read. Recipe v2 fixes the identity
  precision. A deployment that still sets it starts as before.

## [0.11.1] - 2026-10-13

### Security
- PyJWT upgraded to 2.15.1, and the minimum supported version raised to 2.15.
  This fixes the open PyJWT advisories, including the HMAC/asymmetric
  key-confusion guard bypasses, unbounded recursion on deeply nested tokens,
  and JWKS redirect following. Bearer tokens remain pinned to RS256.
- urllib3 upgraded to 2.8.0 (test dependency) and Mako to 1.4.3 (via Alembic).

## [0.11.0] - 2026-10-13

### Added
- **Bulk resolve: `POST /bulk_resolve`.** Send `{"geoids": [...]}` and receive a
  GeoJSON FeatureCollection of the registered geoids, in request order and
  de-duplicated, plus a `not_found` list for the rest. Like `GET /{geoid}`, it is
  public and authentication-invariant. Malformed or empty input returns `422`.
  More geoids than the cap returns `413`, and any other request returns `200`.
- `GEOID_BULK_RESOLVE_MAX_GEOIDS` sets the cap on geoids per request: 1,000 by
  default and 4,000 in review and production.

### Fixed
- The API documentation page no longer shows a lock icon on the public
  operations, which ignore credentials.

### Changed
- Dependency updates: `cryptography` 50.0.0, `anyio` 4.15.1.
- CI workflows restrict `GITHUB_TOKEN` to `contents: read`.
- README and CONTRIBUTING are ready for the public repository, with corrected
  sample walkthrough.

## [0.10.2] - 2026-07-27

### Changed

- The deployed synchronous bulk cap is now **4,000 in review and production**,
  certified on the smaller 1 vCPU / 1 GiB review service for simple farm-plot
  payloads at up to two concurrent requests. The application default remains
  1,000, and the deployed-scale integration timing gate exercises 4,000
  features.
- Capacity evidence now includes exact wire sizes, bounded 2 KiB-property and
  100-vertex geometry probes, Cloud Run/Cloud SQL resource peaks, direct versus
  load-balanced request timing, and verified campaign cleanup.

## [0.10.1] - 2026-07-27

### Fixed
- GeoJSON resolver self links now carry the title `GeoJSON` instead of a null
  title, matching the existing `WKT` title on alternate links.

## [0.10.0] - 2026-07-27

### Changed
- **The three public operations are authentication-invariant until further
  notice.** `POST /items`, `POST /items/bulk`, and `GET /{geoid}` ignore valid,
  malformed, expired, and non-Bearer credentials. Public mints record
  `created_by: null`; the resolver always returns the same geometry +
  `{geoid, uri}` body and public-cache policy. Managed collection writes and the
  hidden external-id resolver keep their existing authentication and
  authorization behavior.
- **Registering a geometry is now idempotent.** Submitting a shape that is
  already registered returns **201 with its existing geoid** — the same status
  code and the same body as a first registration, with no indication that it was
  a duplicate and no second record written. Re-uploading a file, retrying after a
  timeout, or sending overlapping batches now simply converge; there is nothing
  to check first and nothing to reconcile afterwards. **This is a breaking change
  for anyone who branched on the previous 409.**
- **The mint response no longer carries a `collection` field.** It reports the
  geoid and its resolvable URI — not where the record was filed. As a result a
  repeat submission is byte-for-byte identical to a first one and discloses
  nothing about collections the caller cannot see.
- In bulk, an already-registered geometry is reported under **`accepted`** with
  the geoid it already has, rather than as a rejection. A batch containing two
  copies of the same shape therefore accepts both, carrying the same geoid.

### Added
- **`POST /items`** — register one place. The public entry point; no
  authentication required.
- **`POST /items/bulk`** — register many places in one request, same terms.

### Removed
- The duplicate-geometry **409** and its response model, together with the
  caller-aware incumbent-disclosure rules introduced on 2026-07-09 — with no
  conflict to report and no collection in the response, they no longer have
  anything to govern.
- The `geometry_conflict` per-feature reject reason from bulk reports.
- **Nine operations from the published API documentation.** The public surface
  is now exactly three: register a place, register many, and resolve a geoid.
  Collections, `external_id`, grants, `/manage`, `/me/geoids` and the OGC read
  surface remain **fully live with unchanged access rules** — they are simply no
  longer advertised while decisions about their access model are finalised.
  Hiding them is a documentation change, never a security control.

## [0.9.0] - 2026-07-17

### Added
- **Executable request-body examples in Swagger** for the single and bulk mint
  endpoints: obviously-dummy geometries at the identity precision (7 decimals),
  distinct between the two endpoints so first tries never cross-conflict, with
  the `collection_id` path field prefilled with `public`. Repeat clicks answer
  the documented dedup 409 — a live demonstration, not an error.
- A **Performance** section in the README with measured staging numbers: bulk
  ingest ~190 features/s, reads linear to ~280 RPS, ~91 single mints/s, and the
  scaling characteristics behind them.

### Changed
- **The `properties` member is now optional on write bodies** (deliberate
  RFC 7946 §3.2 leniency): a Feature may omit it or send `null` instead of an
  empty object. Submitted properties remain accepted-but-never-persisted, per
  0.6.0.
- The post-deploy smoke test is now a **hard release gate** run against the
  direct service URL on every deploy (review deploys also exercise the full
  write path via an idempotent sentinel); minted links are still verified
  against the public base URL.

### Removed
- The stale k6/locust load-test scripts, which predated the dedup-409 contract;
  `scripts/loadtest.py` is the maintained load harness.

## [0.8.0] - 2026-07-16

### Removed
- **Supersession (`predecessor`) support is removed entirely** — the concept
  has no basis in OGC API Features (Part 1 or the Part 4 draft). The
  always-null `predecessor_geoid` feature property and the never-rendered
  `predecessor-version` link are gone from feature responses, and the unused
  `place.predecessor_id` column (never writable, never populated) is dropped
  by migration 0013. Corrections continue to mint a new geoid.

### Changed
- The immutability error message now reads "place is immutable; corrections
  mint a new geoid" (it no longer names the removed `predecessor_id` column).

## [0.7.0] - 2026-07-16

### Changed — BREAKING
- **The public default collection no longer resolves features by
  `external_id`.** `GET /collections/public/external/{external_id}` now
  answers 400 with an explicit message ("external_id lookup is not available
  in the public collection") — deliberately not a 404, which stays reserved
  for genuinely unknown ids. Resolution by geoid (`GET /{geoid}`) is
  unaffected. Private/managed collections keep the external-id resolver
  unchanged.
- **Duplicate `external_id` values are now accepted in the public default
  collection.** Submitted values are still stored and echoed on member reads,
  but they are no longer unique there — re-submitting an `external_id` with a
  different geometry mints normally instead of failing with 409. Private/
  managed collections keep exact per-collection uniqueness and the 409
  conflict answer.

### Changed
- The configured public-collection slug (`GEOID_PUBLIC_COLLECTION`) is now
  validated at startup; a malformed value fails boot loudly instead of
  seeding an unreachable collection.

## [0.6.0] - 2026-07-16

### Changed — BREAKING
- **Submitted feature properties are no longer stored or returned.** A GeoJSON
  Feature's `properties` object (and any unknown top-level member) is still
  accepted on every write route, per RFC 7946 — but the registry now persists
  only the geometry and its own ingestion record. Full feature bodies (member
  read) no longer echo submitted attributes: `properties` carries exactly the
  server-derived fields (`geoid`, `uri`, `external_id`, `created_at`,
  `originating_instance`, `_geoid_provenance`, and `predecessor_geoid` when
  set). The `_geoid_provenance` block is now exactly
  `{schema: "geoid-prov/0.2", created_by, originating_instance}` — the
  `client` descriptor and `submitted_properties` are gone. Properties already
  stored by earlier versions are removed by migration; minted geoids, dedup
  behavior, and all identifiers are unaffected.

### Fixed
- Requests carrying NUL bytes (a `%00` path parameter or an escaped `\u0000`
  in a JSON body) now answer 422 with a clear message instead of 500. A NUL
  inside a bulk FeatureCollection aborts the whole batch as 422 with nothing
  persisted; resubmitting the cleaned batch converges via dedup.

### Added
- **Optional HTTP caching for the public resolvers**, off by default
  (`GEOID_RESOLVER_CACHE_MAX_AGE=0`). When enabled, anonymous 200s from
  `GET /{geoid}` and the external-id lookup carry a strong `ETag`,
  `Cache-Control: public, max-age=<n>` and `Vary`, and answer conditional
  `If-None-Match` requests with 304; authenticated responses are always
  `private, no-store` and never cached. Disabled in production.

## [0.5.2] - 2026-07-11

### Changed
- **Production now keeps one warm instance** (`min-instances 1`, 4 GiB memory),
  so requests arriving after an idle period skip the multi-second cold start.
  The review environment is unchanged (scale-to-zero, 1 GiB).

### Added
- **JWKS signing keys are prefetched at startup**, so the first authenticated
  request after a cold start no longer pays the 200–340 ms key fetch.

## [0.5.1] - 2026-07-10

### Fixed
- **Single sign-on no longer re-prompts users who already have a live session.**
  The API docs' "Single Sign-On" login now requests the standard
  `openid profile email` scopes on its authorization redirect, so an existing
  realm session is honored and the browser returns already authorized instead of
  showing the login page again. The scopes are a fixed default — the Authorize
  dialog presents no scope checkboxes.

### Added
- `CONTRIBUTING.md` — how to set up a development environment, run the test
  suite, and submit changes.

### Removed
- The provisional data-license placeholder; the repository is licensed
  Apache-2.0 only.

## [0.5.0] - 2026-07-09

### Changed — BREAKING
- **Full feature bodies are now member-only on both resolvers.** `GET /{geoid}`
  and `GET /collections/{id}/external/{external_id}` return the complete feature
  (attributes, provenance, external id, timestamps, collection link) only to
  sysadmin, the feature's original submitter, or holders of any grant (`viewer`
  and up) on its collection. Every other caller — anonymous included — receives a
  masked, geometry-only body: properties reduced to `geoid` and `uri`, links
  reduced to self and the WKT alternate. This is independent of `public_read`.
- **External-id lookup no longer hides existence — it now behaves exactly like
  geoid lookup.** An existing `(collection, external_id)` answers 200 to every
  caller (full or masked body per the rule above); 404 now always means the id
  genuinely does not exist. This supersedes v0.4.0's behavior, where a
  `public_read: false` collection answered the same 404 as an unknown id.
  `public_read`'s single remaining function is naming the incumbent in the
  duplicate-geometry 409 — that disclosure rule itself is unchanged: the 409
  carries the incumbent geoid/uri/collection when the incumbent's collection is
  publicly readable or the caller is a member of it, and null fields otherwise.
- **`writable_anon` is renamed `public_write`** in the collection management API
  (create request and responses). The flag's meaning is unchanged: anyone,
  anonymous included, may mint into the collection.
- `GET /{geoid}` now validates a presented bearer token: a malformed or invalid
  `Authorization: Bearer` header answers 401 instead of being silently ignored.
  Requests with no credentials at all are still anonymous and still resolve.

### Changed
- Granting the `owner` role now requires sysadmin (403 otherwise); a collection
  owner grants `editor`/`viewer` only. Demoting or revoking another owner remains
  an owner-level operation, still subject to the last-owner guard.

### Fixed
- Re-granting an existing grantee with a different role now returns the updated
  role in the response (a stale cached row was previously echoed).

## [0.4.0] - 2026-07-08

### Changed — BREAKING
- **Authentication is Keycloak-only: the static admin token is removed.** Every
  authenticated call now presents a Keycloak access token (RS256 JWT); the
  `GEOID_ADMIN_TOKEN` bearer no longer exists, and the global sysadmin tier is
  granted solely by the `geoid.sysadmin` role. Outside development the service
  refuses to start unless OIDC is configured, so a deployed environment can
  never run with zero authentication paths. Anonymous access is unchanged
  (public reads, and writes into the anonymous-writable collection).
- **Identity recipe v2 (migration 0008, ADR-007): every geoid re-mints.** The
  geometry fingerprint the geoid is derived from is no longer computed by the
  database's GEOS library (whose builds provably disagree with each other); it is
  an engine-independent integer-lattice canonicalization owned by GeoID — the
  same geometry now yields the same geoid on *any* engine, build, or deployment.
  Geoids minted under the previous recipe are void (the registries were reset per
  the re-mint runbook). Dedup semantics are unchanged (same ~1cm exact-match
  precision, same 409-with-incumbent contract).
- **New:** a geometry that *degenerates at the identity precision* — e.g. a
  polygon sliver thinner than ~1cm, or a zero-area bowtie — is now rejected with
  `422 "geometry degenerates at the identity precision (1e-7°)"` (one
  `schema_invalid` reject on the bulk route) instead of being silently merged or
  dropped by the old repair step.
- The golden-vector corpus is regenerated as v2 and is now verifiable without a
  database; the post-deploy canary asserts the deployed SQL recipe is
  byte-identical to the pure-Python reference.

### Added
- **Keycloak authentication** — access tokens (RS256 JWT) validated against the
  FAO realm, mapping the `geoid.sysadmin` role to the global admin tier. Enabled
  at both deployed environments (review and production realms).
- **Per-collection RBAC grants** — `owner`/`editor`/`viewer` roles keyed by
  verified email, managed via
  `POST`/`GET`/`DELETE /collections/{id}/grants[/{email}]` (owner or sysadmin).
- **Private collections** — a collection can be marked `public_read: false`
  (migration 0009): its features are hidden from the external-id resolver (the
  same 404 an unknown id gets) except to sysadmin or grant holders (`viewer` and
  up), and the duplicate-geometry 409 names the incumbent geoid only to callers
  allowed to read the incumbent's collection. Resolution by geoid
  (`GET /{geoid}`) is deliberately unaffected: the geoid itself is the read
  capability.
- `GET /me/geoids` — the authenticated caller's own minted geoids, newest first.
- Sysadmin item inventory: `GET /manage/collections/{id}/items` lists a
  collection's records (geometry-free) for administrators.
- Swagger single-sign-on button (Authorization Code + PKCE), on at the deployed
  environments (gated behind `GEOID_SWAGGER_OAUTH2_ENABLED` elsewhere).
- Post-deploy golden-vector canary: `dedup_vectors.py --check` runs as a Cloud Run
  job against the live database after every migration, failing the deploy on
  identity-recipe drift before the service ships.
- Last-owner guard: revoking or demoting a collection's only `owner` grant is
  blocked with 409 (grant another owner first).
- Database hardening (migration 0007): normalized-grant-email CHECK constraint;
  identity/dedup SQL functions marked `PARALLEL SAFE` with a pinned `search_path`
  (bodies unchanged — identity untouched); dead paging index dropped. (2D-only
  needs no new constraint: the geometry column type already rejects Z/M.)

### Changed
- A grant whose recorded Keycloak subject differs from the caller's is no longer
  honored (403 + server-side warning) — email reuse cannot silently inherit access.
- Unrecognized database integrity errors now answer `500 internal error` (logged
  loudly server-side) instead of a mislabeled `409`.
- Bulk ingest documents its atomicity contract: the batch is one transaction — a
  timeout/disconnect before the response discards all rows, including accepted ones.

### Fixed
- Non-ASCII bearer tokens now answer 401 instead of crashing with a 500.
- The dedup 409 now always names the *stored* incumbent geoid (self-correcting
  against any legacy pre-deterministic row).
- Database/programming failures during a write are no longer masked as
  `422 unparseable GeoJSON`; they surface loudly with server-side logging.
- Application logs (OIDC rejections, JWKS outages, bootstrap) are actually emitted
  in the deployed image; JWKS infrastructure failures log at ERROR.
- Concurrent cold-start bootstrap no longer crashes on the public-collection
  create race.
- Two identical geometries POSTed at the same instant now always converge on the
  ordinary 409-with-incumbent; the loser of the internal insert race no longer
  surfaces an internal error.

## [0.3.0] - 2026-06-24

### Added
- Accept Point and MultiPoint geometries (in addition to Polygon/MultiPolygon);
  lines and GeometryCollection remain unsupported. Identity reuses the frozen v1
  recipe at the same 1e-7 tolerance, so a point dedups exactly as a polygon vertex
  does (409 + incumbent on a match). See ADR-005.

### Changed
- GeoID is now explicitly 2D-only: a geometry carrying a Z (elevation) coordinate
  is rejected with a 422 instead of being silently accepted. See ADR-006.

## [0.2.1] - 2026-06-23

### Changed
- Scrubbed internal planning and team references from API descriptions, code
  comments, and OpenAPI docstrings. Documentation only — no behavioral change.

## [0.2.0] - 2026-06-23

### Removed
- **BREAKING — item listing/filtering/search endpoints removed.** Querying
  items by attribute or bbox is no longer supported via the API.
- **BREAKING — collection reads now require an admin principal.** Listing and
  reading collections is gated behind admin.
- OGC endpoints are hidden from the OpenAPI/Swagger schema.

## [0.1.2] - 2026-06-23

### Changed
- Bulk ingest cap raised to 2,500 features per request (deployed with 1 GiB
  memory and a 600 s request timeout).

### Fixed
- `/health` and OpenAPI now report the real package version (derived from
  package metadata) instead of a hardcoded string.

## [0.1.1] - 2026-06-23

### Security
- Patched `pydantic-settings` to 2.14.2 (GHSA-4xgf-cpjx-pc3j).

## [0.1.0] - 2026-06-22

Initial production release.

### Added
- **Deterministic, content-addressed GeoID** — each ID is a UUIDv8 derived from
  the geometry itself.
- **Global geometry uniqueness** — ingesting a duplicate geometry returns `409`
  with the incumbent geoid.
- **Synchronous multi-geometry bulk POST** for batch ingest.
- **GeoJSON + WKT** geometry output via `?format=`.
- **Durable resolver** served at the app root (`/{geoid}`).
- Collection management API.
- `/health` database-connectivity probe.
- Versioned dedup recipe with pinned golden vectors and a documented re-hash
  procedure.
- Proxy sub-path mount support (`GEOID_ROOT_PATH`).

### Security
- OGC callback hardened against SSRF to internal hosts.
- Patched `starlette` / `cryptography` / `aiohttp`.
