"""The resolvable forms of a geoid: the bare UUID and the URI ``<base_url>/<uuid>``.

The geoid is a content-addressed UUIDv8 that the database derives from the geometry
(ADR-004). ``geoid_from_geom_hash`` is the Python mirror, re-exported from the frozen
recipe module that the fao-geoid package ships (ADR-011).
"""

from __future__ import annotations

import uuid

from fao_geoid._identity import geoid_from_geom_hash

__all__ = ["geoid_from_geom_hash", "uri_for"]


def uri_for(value: uuid.UUID, base_url: str) -> str:
    """Derive the durable resolver URI ``<base_url>/<uuid>``."""
    return f"{base_url.rstrip('/')}/{value}"
