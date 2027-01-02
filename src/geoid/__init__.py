"""GeoID — a global, federated registry that mints immutable, secure identifiers
for geospatial places and resolves them back to their geometry.

The product's value is the *write path*: mint an immutable geoid (a content-addressed
UUIDv8 derived from the canonical geometry hash), deduplicate by that same hash, attach
provenance, and accept anonymous contributions. The read path resolves geoids:
``GET /{geoid}`` and ``POST /bulk_resolve``.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    # pyproject.toml is the only place the version is written.
    __version__ = version("geoid")
except PackageNotFoundError:  # uninstalled source tree — no dist metadata to read
    __version__ = "0.0.0+unknown"
