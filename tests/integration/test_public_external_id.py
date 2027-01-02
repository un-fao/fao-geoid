"""Public default collection external_id rules (migration 0012).

Submitted external_id values are stored and echoed on reads, but in the
reserved public collection they are neither unique (duplicates mint) nor
resolvable (the external-id lookup answers an explicit 400 — never a masking
404, which this API reserves for a genuinely unknown id). Private/managed
collections keep exact uniqueness + the 409 mapping, pinned in test_registry_api
and test_bulk_items; test_cli_migrate reads the index as migrated.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from .feature_builders import square as _square

pytestmark = pytest.mark.integration


async def test_public_duplicate_external_id_both_mint_and_store(client, session):
    a = await client.post("/collections/public/items", json=_square(0, 0, external_id="dup-pub"))
    b = await client.post("/collections/public/items", json=_square(10, 10, external_id="dup-pub"))
    assert a.status_code == 201, a.text
    assert b.status_code == 201, b.text

    # The public resolver is always masked, so pin storage directly.
    for resp in (a, b):
        stored = (
            await session.execute(
                text("SELECT external_id FROM place WHERE id = :id"),
                {"id": resp.json()["geoid"]},
            )
        ).scalar_one()
        assert stored == "dup-pub"


async def test_public_external_id_lookup_answers_explicit_400(client):
    minted = await client.post(
        "/collections/public/items", json=_square(20, 20, external_id="lk-1")
    )
    assert minted.status_code == 201

    resp = await client.get("/collections/public/external/lk-1")
    assert resp.status_code == 400
    assert (
        resp.json()["message"] == "external_id lookup is not available in the public collection "
        "'public'"
    )
    # Same explicit 400 for an unknown value — the guard fires before any
    # lookup, so 404 stays reserved for genuinely unknown ids elsewhere.
    assert (await client.get("/collections/public/external/nope")).status_code == 400
