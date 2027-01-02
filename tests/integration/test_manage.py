"""Integration tests for the management slice."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration


async def test_create_collection(client, admin_headers):
    coll = await client.post(
        "/manage/collections",
        headers=admin_headers,
        json={"id": "eudr", "title": "EUDR plots", "public_write": False},
    )
    assert coll.status_code == 201
    body = coll.json()
    assert body["id"] == "eudr"
    assert body["title"] == "EUDR plots"
    assert body["public_write"] is False
    # The catalog tier is hidden: no internal UUID, no catalog_id in the response.
    assert set(body) == {"id", "title", "public_write", "public_read", "metadata"}


async def test_duplicate_collection_id_returns_409(client, admin_headers):
    first = await client.post("/manage/collections", headers=admin_headers, json={"id": "dupe"})
    assert first.status_code == 201
    second = await client.post("/manage/collections", headers=admin_headers, json={"id": "dupe"})
    assert second.status_code == 409
    body = second.json()
    assert body["message"] == "collection id already exists"
    assert body["constraint"] == "uq_collection_catalog_slug"


async def test_list_collections_slice(client, admin_headers):
    await client.post("/manage/collections", headers=admin_headers, json={"id": "a"})
    await client.post("/manage/collections", headers=admin_headers, json={"id": "b"})

    body = (await client.get("/manage/collections", headers=admin_headers)).json()
    # The bootstrap `public` collection is always present alongside the two created here.
    assert {c["id"] for c in body} == {"public", "a", "b"}


async def test_catalog_routes_are_gone(client, admin_headers):
    assert (await client.get("/manage/catalogs", headers=admin_headers)).status_code == 404
    resp = await client.post("/manage/catalogs", headers=admin_headers, json={"id": "x"})
    assert resp.status_code == 404


@pytest.mark.parametrize("grid", [1e-7, None])
async def test_collection_create_rejects_any_dedup_grid(client, admin_headers, grid):
    # Geometry dedup is global: there is no per-collection grid, so the key is
    # rejected outright (422) rather than silently ignored — silently dropping
    # it would let an admin believe an override took.
    resp = await client.post(
        "/manage/collections",
        headers=admin_headers,
        json={"id": "v", "metadata": {"dedup_grid": grid}},
    )
    assert resp.status_code == 422
