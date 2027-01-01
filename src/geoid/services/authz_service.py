"""Per-collection authorization decisions (precedence + the one grant DB touch).

Precedence (highest first): **sysadmin** (Keycloak's ``geoid.sysadmin`` role)
bypasses every per-collection check; then the grant ladder
**owner > editor > viewer**; then the data-layer fallback (``public_write``)
for callers with no grant. ``public_read`` is inert and retained only for
database/schema alignment.

:func:`load_caller_grant` is the single grant lookup — it finds none (no
query needed) for sysadmin / anonymous / unverified-email callers, who never carry
a per-collection grant, and otherwise the caller's grant (recording the Keycloak
``sub`` on first authorized access). The ``can_*`` predicates are pure.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from geoid.deps import Principal
from geoid.domain.roles import Role, role_at_least
from geoid.models import Collection, CollectionGrant
from geoid.repositories import grant_repo

logger = logging.getLogger(__name__)


async def load_caller_grant(
    session: AsyncSession,
    principal: Principal,
    collection_id: uuid.UUID,
    collection_slug: str,
) -> tuple[CollectionGrant | None, bool]:
    """The ONE per-collection grant DB touch: ``(grant, is_new_claim)``.

    Takes the collection facts as scalars (``collection_slug`` is log-only) so
    callers holding a read-path row or an ``InsertResult`` never refetch the
    Collection just to look up a grant.

    The grant is ``None`` without querying for the sysadmin tier, anonymous callers, and
    callers whose email is absent or unverified (grants are keyed by verified email).
    Otherwise the caller's grant on this collection — and if that grant's
    ``principal_subject`` was null, the caller claims it now (records the Keycloak
    ``sub`` on first authorized access). A grant whose recorded ``sub`` differs
    from the caller's is NOT honored (deny + WARNING log): a reused/reassigned email
    with a new Keycloak identity must not silently inherit the grant, and neither may
    the loser of two first uses at the same moment.

    ``is_new_claim`` is True if this call claimed the grant: its row then stays locked
    until the transaction ends.
    """
    if principal.is_admin or principal.is_anonymous:
        return None, False
    if not principal.email_verified or not principal.email:
        return None, False
    is_new_claim = False
    grant = await grant_repo.get_grant(session, collection_id, principal.email)
    while grant is not None and grant.principal_subject is None:
        # A claim that finds no row means the grant was claimed, revoked or re-created
        # since it was read, so judge the one that is there now.
        claimed = await grant_repo.claim_grant(session, grant.id, principal.subject)
        is_new_claim = claimed is not None
        grant = claimed or await grant_repo.get_grant(
            session, collection_id, principal.email, refresh=True
        )
    if grant is None:
        return None, False
    if grant.principal_subject != principal.subject:
        logger.warning(
            "grant subject mismatch for %s on collection %s: stored sub differs from "
            "caller sub — grant not honored (email reuse or IdP identity change?)",
            principal.email,
            collection_slug,
        )
        return None, False
    return grant, is_new_claim


def can_write(principal: Principal, collection: Collection, grant: CollectionGrant | None) -> bool:
    """sysadmin OR an editor/owner grant OR a public_write collection → may write.

    Preserves both legacy paths: anonymous-into-public_write and
    authenticated-into-public_write. An authenticated non-grantee facing a
    non-writable collection falls through to False → 403.
    """
    return (
        principal.is_admin
        or (grant is not None and role_at_least(grant.role, Role.EDITOR))
        or collection.public_write
    )


def can_see_metadata(
    principal: Principal, created_by: str | None, grant: CollectionGrant | None
) -> bool:
    """sysadmin OR the feature's creator OR any grant (viewer+) → full metadata.

    Metadata visibility on caller-aware managed reads is membership-based and
    ``public_read``-independent (client ruling 2026-07-09): everyone else gets the
    geometry-only masked body. The public geoid resolver no longer calls this
    predicate because its body is authentication-invariant. The non-null subject
    guard is load-bearing — anonymous mints record ``created_by=None``, and an
    anonymous caller (``subject=None``) must never match them.
    """
    return (
        principal.is_admin
        or (principal.subject is not None and created_by == principal.subject)
        or grant is not None
    )


def can_manage(principal: Principal, collection: Collection, grant: CollectionGrant | None) -> bool:
    """sysadmin OR an owner grant → may change grants."""
    return principal.is_admin or (grant is not None and grant.role == Role.OWNER.value)
