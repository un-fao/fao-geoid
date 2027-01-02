"""Provenance shaping — the ``geoid-prov/0.2`` contract.

Provenance is an append-only JSON object stored on the place. It records *who*
(``created_by``; ``null`` for anonymous contributions) and *which instance*
minted it (``originating_instance``; the federation seam) — nothing else.
Submitted GeoJSON ``properties`` are accepted (RFC 7946) but never persisted.

Authority *over* a place is not provenance: it belongs in the ``authority_assertion``
table (:mod:`geoid.models.stubs`).
"""

from __future__ import annotations

from typing import Any

PROV_SCHEMA = "geoid-prov/0.2"


def build_provenance(*, created_by: str | None, originating_instance: str) -> dict[str, Any]:
    """Build the canonical provenance object stored on ``place.provenance``."""
    return {
        "schema": PROV_SCHEMA,
        "created_by": created_by,
        "originating_instance": originating_instance,
    }
