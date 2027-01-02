"""OGC API Features read router — landing, conformance, collections.

The item read surface (Features listing / CQL2 filtering / queryables / single
feature) has been removed: no endpoint may enumerate, filter, or search a
collection's geometries. Resolving a geoid you already hold is the durable
``GET /{geoid}`` resolver (``api/places.py``), the only resolution path.
Listing/describing collections is kept but gated behind the sysadmin role
(``require_admin``), matching ``GET /manage/collections``. Landing and
``/conformance`` stay public.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from geoid.config import Settings, get_settings
from geoid.db import get_session
from geoid.deps import require_admin
from geoid.repositories import collection_repo, place_repo
from geoid.schemas.ogc import (
    CollectionDesc,
    CollectionsResponse,
    ConformanceDeclaration,
    LandingPage,
    Link,
)
from geoid.services import listing_service, ogc_service

router = APIRouter(tags=["ogc"])


@router.get("/", summary="OGC API Features landing page")
async def landing(settings: Settings = Depends(get_settings)) -> LandingPage:
    return ogc_service.landing_page(settings)


@router.get("/conformance")
async def conformance() -> ConformanceDeclaration:
    return ogc_service.conformance()


@router.get(
    "/collections",
    dependencies=[Depends(require_admin)],
)
async def list_collections(
    session: AsyncSession = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
) -> CollectionsResponse:
    collections = await collection_repo.list_all(session)
    base = settings.base_url_clean
    # One batched ST_Extent query for all collections (avoids the N+1 full scans).
    extents = await place_repo.collection_extents(session, [c.id for c in collections])
    descs = [
        ogc_service.collection_desc(
            settings, slug=c.slug, title=c.title, extent_bbox=extents.get(c.id)
        )
        for c in collections
    ]
    return CollectionsResponse(
        links=[
            Link(href=f"{base}/collections", rel="self", type="application/json"),
            Link(href=f"{base}/", rel="parent", type="application/json"),
        ],
        collections=descs,
    )


@router.get(
    "/collections/{collection_id}",
    dependencies=[Depends(require_admin)],
)
async def describe_collection(
    collection_id: str,
    session: AsyncSession = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
) -> CollectionDesc:
    collection = await listing_service.require_collection(session, collection_id)
    extents = await place_repo.collection_extents(session, [collection.id])
    return ogc_service.collection_desc(
        settings,
        slug=collection.slug,
        title=collection.title,
        extent_bbox=extents.get(collection.id),
    )
