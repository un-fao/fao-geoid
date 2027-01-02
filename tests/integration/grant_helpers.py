"""Collection, grant and mint helpers shared by the grant suites."""

from __future__ import annotations

# The helpers close over ADMIN; each suite's autouse fixture repopulates it per test
# with a fresh sysadmin JWT.
ADMIN: dict[str, str] = {}


async def create(client, slug: str, **over) -> None:
    body = {"id": slug, "public_write": False, **over}
    resp = await client.post("/manage/collections", headers=ADMIN, json=body)
    assert resp.status_code == 201, resp.text


async def grant(client, slug: str, email: str, role: str) -> None:
    resp = await client.post(
        f"/collections/{slug}/grants", headers=ADMIN, json={"email": email, "role": role}
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["role"] == role


async def mint(client, slug: str, feature: dict, headers: dict | None = None) -> dict:
    """Mint as ``headers``: the sysadmin when omitted, anonymous when empty."""
    headers = ADMIN if headers is None else headers
    resp = await client.post(f"/collections/{slug}/items", headers=headers, json=feature)
    assert resp.status_code == 201, resp.text
    return resp.json()
