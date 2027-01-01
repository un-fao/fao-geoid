"""Collection data access.

OGC API Features addresses collections by a flat ``{collectionId}``; we treat the
collection ``slug`` as that id. Slug uniqueness is per-catalog (the DB
constraint), so a multi-catalog deployment could in principle have a slug
collision — :func:`get_by_slug` resolves the first match and the single default
catalog makes this unambiguous in the default single-catalog deployment. Pass
``catalog_id`` to scope it.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from geoid.models import Collection


async def get_by_slug(
    session: AsyncSession,
    slug: str,
    *,
    catalog_id: uuid.UUID | None = None,
    lock: bool = False,
) -> Collection | None:
    """Load a collection by slug; ``lock`` makes other locking callers wait for this
    transaction. FOR NO KEY UPDATE, because a plain FOR UPDATE would also wait for
    every running upload (each insert holds a key-share lock through its foreign key).
    """
    stmt = select(Collection).where(Collection.slug == slug)
    if catalog_id is not None:
        stmt = stmt.where(Collection.catalog_id == catalog_id)
    stmt = stmt.order_by(Collection.slug.asc()).limit(1)
    if lock:
        stmt = stmt.with_for_update(key_share=True)
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_all(session: AsyncSession) -> list[Collection]:
    stmt = select(Collection).order_by(Collection.slug.asc())
    return list((await session.execute(stmt)).scalars().all())


async def create(
    session: AsyncSession,
    *,
    catalog_id: uuid.UUID,
    slug: str,
    title: str | None = None,
    public_write: bool = False,
    public_read: bool = True,
    metadata: dict[str, Any] | None = None,
) -> Collection:
    collection = Collection(
        id=uuid.uuid4(),
        catalog_id=catalog_id,
        slug=slug,
        title=title,
        public_write=public_write,
        public_read=public_read,
        meta=metadata or {},
    )
    session.add(collection)
    await session.flush()
    return collection
