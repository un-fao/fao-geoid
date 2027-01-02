"""SQLAlchemy ORM models.

The schema is owned by the Alembic migrations, which carry triggers and functions that
autogenerate cannot express. Only the tables queried through the ORM and the unused
``authority_assertion`` stub are mapped. ``place`` and ``geoid_registry`` go through raw
SQL in ``place_repo``, and a trigger fills ``change_log``. Autogenerate is not supported:
it would propose to drop the unmapped tables (see ``migrations/env.py``).

Constraint names here MUST match the migration — ``api/errors.py`` switches on
them to map SQLSTATE 23505 to the right HTTP status.
"""

from geoid.models.catalog import Catalog
from geoid.models.collection import Collection
from geoid.models.collection_grant import CollectionGrant
from geoid.models.stubs import AuthorityAssertion

__all__ = [
    "Catalog",
    "Collection",
    "CollectionGrant",
    "AuthorityAssertion",
]

# Constraint names referenced by error mapping (single source of truth).
UQ_COLLECTION_CATALOG_SLUG = "uq_collection_catalog_slug"
# Since 0012 a partial UNIQUE INDEX (public collection excluded), not a table
# constraint — Postgres still reports its violations under this name.
UQ_PLACE_EXTERNAL_ID = "uq_place_collection_external_id"
# The global geometry-dedup UNIQUE lives on geoid_registry (sharding-ready), not place.
UQ_GEOID_REGISTRY_GEOM_HASH = "uq_geoid_registry_geom_hash"
PK_GEOID_REGISTRY = "geoid_registry_pkey"
PK_PLACE = "place_pkey"
# Hardening CHECK (migration 0007). Surfaces as SQLSTATE 23514; named here for
# tests/diagnostics. (2D-only needs no CHECK: the place.geom column typmod
# geometry(Geometry, 4326) already rejects Z/M at the type level.)
CK_COLLECTION_GRANT_EMAIL_NORMALIZED = "ck_collection_grant_email_normalized"
