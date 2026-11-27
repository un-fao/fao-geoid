"""The geoid identifier: a deterministic, content-addressed UUIDv8 derived from the
geometry, plus the read-time derivations.

The *one unrecoverable decision* in the system is that every geoid is an immutable,
**content-addressed** UUIDv8 (RFC 9562 §5.8): the first 16 bytes of the geometry's
canonical SHA-256 ``geom_hash`` with the version (8) and variant bits stamped
(:func:`geoid_from_geom_hash`). Identity is therefore a pure function of the canonical
geometry — the same geometry yields the same geoid on every deployment (federation
without coordination), and re-creating a deleted geometry recovers its geoid. The
authoritative value is computed DB-side in the arbiter CTE (migration 0004's SQL
``geoid_from_geom_hash``) from the very ``geom_hash`` used for dedup, so identity and
dedup can never drift; the Python mirror (:func:`geoid_from_geom_hash`, in
``fao_geoid._identity``) must stay byte-identical.
RFC 9562 §6.5 mandates UUIDv8 (not the SHA-1 v5) for SHA-256-based name UUIDs.

On read we derive the resolvable form from the bare UUID:

* a URI            ``<base_url>/<uuid>``
"""

from __future__ import annotations

import uuid

# Moved to the frozen recipe module the fao-geoid package ships (ADR-011).
from fao_geoid._identity import geoid_from_geom_hash

__all__ = ["derive_identifiers", "geoid_from_geom_hash", "uri_for"]


def uri_for(value: uuid.UUID, base_url: str) -> str:
    """Derive the durable resolver URI ``<base_url>/<uuid>``."""
    return f"{base_url.rstrip('/')}/{value}"


def derive_identifiers(value: uuid.UUID, *, base_url: str) -> dict[str, str]:
    """Bundle the resolvable forms returned by POST / GET: ``geoid`` and ``uri``."""
    return {"geoid": str(value), "uri": uri_for(value, base_url)}
