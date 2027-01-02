"""Catalog data access.

The catalog is a single, internal create-once row — the anchor that scopes
collections (and the seam for a future multi-catalog/federated deployment). It is
**not** part of the API surface — collections are the flat entry point. Bootstrap
guarantees the one default catalog via :func:`get_or_create_default`.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from geoid.models import Catalog

DEFAULT_CATALOG_SLUG = "geoid"


async def get_or_create_default(session: AsyncSession) -> Catalog:
    """Return the single default catalog, creating it on first call (idempotent)."""
    stmt = select(Catalog).where(Catalog.slug == DEFAULT_CATALOG_SLUG)
    catalog = (await session.execute(stmt)).scalar_one_or_none()
    if catalog is None:
        catalog = Catalog(id=uuid.uuid4(), slug=DEFAULT_CATALOG_SLUG, title="GeoID", meta={})
        session.add(catalog)
        await session.flush()
    return catalog
