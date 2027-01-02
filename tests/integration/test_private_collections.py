"""Integration: the inert ``public_read`` field, a repeat of a private incumbent
(single + bulk), ``GET /me/geoids``, and the sysadmin ``/manage`` item inventory.

Who sees which body on the resolvers is pinned in ``test_authz_scenarios.py``.
"""

from __future__ import annotations

import pytest

from .feature_builders import square as _square
from .grant_helpers import ADMIN
from .grant_helpers import create as _create
from .grant_helpers import mint as _mint

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _admin_credential(admin_headers):
    ADMIN.clear()
    ADMIN.update(admin_headers)


# --- public_read ----------------------------------------------------------------


async def test_public_read_is_reported_as_stored_and_defaults_true(client, admin_headers):
    plain = {"id": "plain"}
    closed = {"id": "closed", "public_read": False}
    created = [
        (await client.post("/manage/collections", headers=admin_headers, json=body)).json()
        for body in (plain, closed)
    ]
    listed = (await client.get("/manage/collections", headers=admin_headers)).json()

    assert {c["id"]: c["public_read"] for c in created} == {"plain": True, "closed": False}
    assert {c["id"]: c["public_read"] for c in listed} == {
        "public": True,
        "plain": True,
        "closed": False,
    }


async def test_external_id_resolver_rejects_malformed_bearer(client, ext_collection):
    # The external-id resolver keeps require_principal: a PRESENT-but-invalid
    # credential is 401, never silently anonymous. (A managed collection — the
    # public one no longer resolves by external_id at all.)
    await _mint(client, ext_collection, _square(15, 15, external_id="mb-1"))
    resp = await client.get(
        f"/collections/{ext_collection}/external/mb-1", headers={"Authorization": "Bearer nope"}
    )
    assert resp.status_code == 401


# --- cross-collection repeats reveal nothing about the incumbent ------------------
# A repeat mint answers 201 with the existing geoid, in a body that names no collection. That
# uniform body is what dissolves the probe oracle — a stranger POSTing a guessed
# geometry can no longer learn where, or whether, it already lives.


async def test_repeat_of_a_private_incumbent_mints_201_and_names_no_collection(
    oidc_client, make_token, bearer
):
    await _create(oidc_client, "priv-d", public_read=False)
    minted = await _mint(oidc_client, "priv-d", _square(30, 30))

    stranger = bearer(make_token(sub="kc-st", email="stranger@x.org"))
    for headers in (stranger, None):
        resp = await oidc_client.post(
            "/collections/public/items", headers=headers, json=_square(30, 30)
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body == {"geoid": minted["geoid"], "uri": minted["uri"], "external_id": None}
        assert resp.headers["Location"] == minted["uri"]


async def test_bulk_repeat_of_a_private_incumbent_is_accepted(oidc_client, make_token, bearer):
    await _create(oidc_client, "priv-b", public_read=False)
    minted = await _mint(oidc_client, "priv-b", _square(70, 70))

    stranger = bearer(make_token(sub="kc-st", email="stranger@x.org"))
    fc = {"type": "FeatureCollection", "features": [_square(70, 70), _square(80, 80)]}
    report = (
        await oidc_client.post("/collections/public/items/bulk", headers=stranger, json=fc)
    ).json()
    assert report["summary"] == {"received": 2, "accepted": 2, "rejected": 0}
    assert report["accepted"][0]["geoid"] == minted["geoid"]
    assert "collection" not in report["accepted"][0]


# --- GET /me/geoids ---------------------------------------------------------------


async def test_me_geoids_requires_authentication(client):
    assert (await client.get("/me/geoids")).status_code == 401


async def test_me_geoids_lists_only_own_mints_newest_first(oidc_client, make_token, bearer):
    alice = bearer(make_token(sub="kc-alice", email="alice@x.org"))
    bob = bearer(make_token(sub="kc-bob", email="bob@x.org"))
    await _create(oidc_client, "authored", public_write=True)
    first = await _mint(oidc_client, "authored", _square(100, 10), headers=alice)
    second = await _mint(
        oidc_client, "authored", _square(102, 10, external_id="mine"), headers=alice
    )
    await _mint(oidc_client, "authored", _square(104, 10), headers=bob)

    resp = await oidc_client.get("/me/geoids", headers=alice)
    assert resp.status_code == 200
    records = resp.json()
    assert [r["geoid"] for r in records] == [second["geoid"], first["geoid"]]
    assert all(
        set(r) == {"geoid", "uri", "collection", "external_id", "created_at"} for r in records
    )
    assert records[0]["external_id"] == "mine"
    assert records[0]["collection"] == "authored"

    bobs = (await oidc_client.get("/me/geoids", headers=bob)).json()
    assert len(bobs) == 1

    nobody = bearer(make_token(sub="kc-dave", email="dave@x.org"))
    assert (await oidc_client.get("/me/geoids", headers=nobody)).json() == []


async def test_me_geoids_pagination(oidc_client, make_token, bearer):
    carol = bearer(make_token(sub="kc-carol", email="carol@x.org"))
    await _create(oidc_client, "carol-authored", public_write=True)
    minted = {
        (await _mint(oidc_client, "carol-authored", _square(110 + 2 * i, 20), headers=carol))[
            "geoid"
        ]
        for i in range(3)
    }
    page1 = (await oidc_client.get("/me/geoids?limit=2", headers=carol)).json()
    page2 = (await oidc_client.get("/me/geoids?limit=2&offset=2", headers=carol)).json()
    assert len(page1) == 2 and len(page2) == 1
    assert {r["geoid"] for r in page1 + page2} == minted
    assert (await oidc_client.get("/me/geoids?limit=0", headers=carol)).status_code == 422


# --- sysadmin /manage item inventory ------------------------------------------------


async def test_manage_items_unknown_collection_is_404(client, admin_headers):
    resp = await client.get("/manage/collections/nope/items", headers=admin_headers)
    assert resp.status_code == 404


async def test_manage_items_lists_collection_inventory(client, admin_headers):
    await _create(client, "inv2", public_read=False)
    first = await _mint(client, "inv2", _square(120, 30))
    second = await _mint(client, "inv2", _square(122, 30, external_id="b"))

    records = (await client.get("/manage/collections/inv2/items", headers=admin_headers)).json()
    assert [r["geoid"] for r in records] == [second["geoid"], first["geoid"]]
    assert all(
        set(r) == {"geoid", "uri", "collection", "external_id", "created_at"} for r in records
    )
    assert all(r["collection"] == "inv2" for r in records)

    page = (
        await client.get("/manage/collections/inv2/items?limit=1", headers=admin_headers)
    ).json()
    assert len(page) == 1
