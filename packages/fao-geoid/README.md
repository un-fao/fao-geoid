# fao-geoid

Compute GeoID identifiers offline, and resolve or register them through the GeoID API.

A geoid is a pure function of a geometry: the coordinates are snapped to a 1e-7° integer
lattice, put in a canonical order, hashed with SHA-256 and stamped as a UUIDv8. This package
ships the exact code the GeoID server runs, so the geoid you compute on your machine is the
geoid a server on recipe v2 (migration 0008 and later) returns when you register the same
geometry.

```bash
pip install fao-geoid              # offline minting, no dependencies
pip install "fao-geoid[http]"      # + the API client (httpx)
pip install "fao-geoid[geometry]"  # + offline WKT input and check_valid=True (shapely)
```

Python 3.11 or later.

## Offline: `mint` and `mint_many`

```python
from fao_geoid import mint, mint_many

square = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
mint(square)
# UUID('169dc6c3-af8c-80d4-a0b3-436d1bbbde86')
```

`mint` takes a GeoJSON geometry, a GeoJSON Feature, any object with `__geo_interface__`
(a shapely geometry, for example) or a WKT string. WKT needs the `geometry` extra. Supported
types are Point, MultiPoint, LineString, MultiLineString, Polygon and MultiPolygon, in EPSG:4326
lon/lat, 2D only.

A line and its reverse get the same geoid, and so do two listings of a closed line that start at
different vertices. The server keeps the vertex order it received first, so resolving a line can
return the opposite direction to the one you submitted. Keep flow, travel or survey direction in your
own data. A closed line and the polygon it encloses have different geoids. Registering a line needs a
server that accepts lines (migration 0016 and later); an older one rejects it.

Nothing is sent anywhere and nothing is registered. A geometry or Feature `id` the server would
reject on structure (bad nesting, an unclosed ring, Z coordinates, a latitude outside [-90, 90], a
ring or line that collapses on the lattice, an `id` that is not a string or integer) raises
`InvalidGeometryError`, which is also a `ValueError`. Other Feature members, such as
`properties` and `bbox`, are ignored and never sent.

Topology is not checked by default. `mint(g, check_valid=True)` adds the OGC validity check
the server's database applies, so a self-intersecting polygon is rejected offline too.

`mint_many` takes an iterable of inputs, a FeatureCollection dict, or an object whose
`__geo_interface__` is a FeatureCollection, and returns a list in input order:

```python
mint_many([square, {"type": "Point", "coordinates": [12.5, 41.9]}])
mint_many(feature_collection, errors="coerce")  # None where an input is invalid
```

With the default `errors="raise"`, the error carries `.index`, the position of the bad input.

## Online: `Client`

```python
from fao_geoid import Client, mint

with Client("https://example.org/geoid") as client:  # origin plus any path prefix
    result = client.register(square, external_id="plot-17")
    assert result["geoid"] == str(mint(square))

    client.resolve(result["geoid"])                 # the GeoJSON Feature
    client.resolve(result["geoid"], format="wkt")   # its geometry as WKT

    report = client.register_many(features)         # {summary, accepted, rejected}
    found = client.resolve_many(geoids)             # {type, features, not_found}
```

The client talks only to the public HTTP API; it has no database access. The server does the
validation, deduplication and commit, and a successful response means the write is stored.
Results are the API's JSON as plain dicts (WKT from `resolve(..., format="wkt")` is a string),
so `geoid` is a string; compare with `str(mint(g)) == result["geoid"]`.

- `register` sends only the geometry and the Feature `id` (as `external_id`; the keyword
  overrides it). Structured inputs are checked locally first. WKT strings are forwarded as
  they are and validated by the server, so the `http` extra alone is enough to register WKT.
- `register_many` and `resolve_many` send chunks of `chunk_size` (default 1000, at most 4000)
  one after another and merge the results. In `register_many`, every `index` in the report is
  the position in your input, and inputs that fail the local checks are listed in `rejected`
  with `reason="schema_invalid"` without being sent.
- `resolve` raises `NotFoundError` for an unknown geoid. `resolve_many` lists unknown ids in
  `not_found` and returns each geoid once, in the order first requested.
- Network errors and 429, 502, 503 and 504 responses are retried (`retries=2`, with backoff, or
  after the response's `Retry-After`, up to 60 s). Other errors, and a success response the
  client cannot use (not JSON, or without the fields it reads), raise `APIError` with `.status`
  and `.body`; network failures raise `TransportError`. Retrying a registration is safe: the
  same geometry always gets the same geoid.
- Each try waits up to `timeout` seconds (600 by default) to connect, and again for each wait on
  data. The value also applies when you pass your own `http_client`, whose own timeout is not
  used: for a shorter limit, pass `Client(url, http_client=..., timeout=30)`.
- If a batch request fails partway, the `APIError` or `TransportError` carries `.offset` (the
  input position where the failed chunk starts) and `.partial` (the merged results of the chunks
  before it). In `register_many`, every accepted row in `.partial` is already stored. After a
  timeout the failed chunk may or may not have been stored; submit it again. In
  `register_many`, an exception raised by your own input iterator propagates as it is, after
  the earlier chunks were sent; `resolve_many` reads and checks every id before its first
  request.
- The base URL takes no credentials, query or fragment (httpx logs request URLs). Pass
  `http_client=httpx.Client(...)` for authentication, proxies or custom TLS. You keep ownership
  of it: `Client.close()` only closes a connection pool it created.

## Precision

The geoid depends on the binary64 values of the coordinates, not on how they are written.
Python floats and numpy float64 values are used exactly; `Decimal` and numeric strings are
converted with correct rounding. Losing precision before minting (float32, rounding, or the
9-decimal GeoJSON a resolver returns) changes the geoid only when it moves a coordinate across a
lattice rounding boundary. A shift of 1e-8° has about a 1 in 10 chance of that for each
full-precision coordinate value, so most points keep their geoid and most polygons with 20 or more
vertices get a new one. Keep the original coordinates, and treat the registered geoid as the
reference.

## Performance

Offline minting runs at roughly 2.7 million vertices per second on one core: about 4 µs for a
small polygon and 2 ms for a 5,000-vertex one. Registering is limited by the server's write
path, so a large batch takes minutes where minting it takes under a second. Importing shapely
costs about 0.1 s, paid only for WKT input or `check_valid=True`.

For large uploads, keep the default `chunk_size` of 1000 and run at most two `register_many` calls
at a time. That is the load the service has been tested with, and two uploads side by side did not
slow each other down. A larger chunk does not make the server faster per geometry, and there is more
to send again if a request fails. Use a smaller one for geometries with thousands of vertices.

Two things to watch with big inputs:

- `resolve_many` responses are built whole, and the server's platform caps a response's size.
  Lower `chunk_size` when resolving detailed geometries.
- A GeoDataFrame's `__geo_interface__` builds the whole FeatureCollection in memory. For very
  large frames pass `gdf.iterfeatures()` instead, which streams the Features and keeps their
  ids.

## Stability

The identity recipe is frozen (`RECIPE_VERSION == "v2"`). `mint`, `mint_many` and the
registration and resolution routes of a server on recipe v2 return the same geoid for a geometry
in every release. If a new recipe is ever introduced it will be opt-in, and every v2 geoid will
stay resolvable. The decision record is ADR-011 in the GeoID repository.

## License

Apache-2.0.
