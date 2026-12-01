"""Identity recipe v2 (ADR-007): re-exported from the frozen ``fao_geoid._identity``.

The server and the fao-geoid package run one implementation, so an offline mint
and a server registration can never drift (ADR-011). The database still computes
the authoritative value (migration 0008's ``geoid_geom_hash_v2``).
"""

from fao_geoid._identity import (
    DEGENERATE_MESSAGE,
    RECIPE_VERSION,
    SCALE,
    DegenerateGeometryError,
    canonical_bytes,
    geoid_v2,
    geom_hash_v2,
    quantize,
)

__all__ = [
    "DEGENERATE_MESSAGE",
    "RECIPE_VERSION",
    "SCALE",
    "DegenerateGeometryError",
    "canonical_bytes",
    "geoid_v2",
    "geom_hash_v2",
    "quantize",
]
