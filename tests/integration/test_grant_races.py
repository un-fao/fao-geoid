"""Grant rules hold when requests overlap.

Each test holds both requests at the point where they used to go wrong, so the outcome
does not depend on timing.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from geoid.repositories import place_repo

pytestmark = pytest.mark.integration

_LOCK = text("LOCK TABLE collection_grant IN SHARE MODE")
_WAITING = text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")


def _square(x: float) -> dict:
    ring = [[x, 0], [x + 1, 0], [x + 1, 1], [x, 1], [x, 0]]
    return {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]}}


async def _until_blocked(session, count: int) -> None:
    for _ in range(200):
        await session.execute(text("SELECT pg_stat_clear_snapshot()"))
        if await session.scalar(_WAITING) >= count:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"{count} requests were expected to wait for a lock")


async def _overlap(session, *requests, meanwhile=()) -> list:
    """Send ``requests`` at once, hold them at their first write to a grant, run the
    ``meanwhile`` SQL, and return the responses."""
    await session.execute(_LOCK)
    tasks = [asyncio.create_task(request) for request in requests]
    try:
        await _until_blocked(session, len(tasks))
        for statement in meanwhile:
            await session.execute(text(statement))
        await session.commit()
        return await asyncio.gather(*tasks)
    finally:
        await session.rollback()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture
async def team(oidc_client, admin_headers):
    """Create collection ``team`` and return a function that adds a grant to it."""
    resp = await oidc_client.post(
        "/manage/collections", headers=admin_headers, json={"id": "team", "public_write": False}
    )
    assert resp.status_code == 201, resp.text

    async def grant(email: str, role: str):
        resp = await oidc_client.post(
            "/collections/team/grants", headers=admin_headers, json={"email": email, "role": role}
        )
        assert resp.status_code == 201, resp.text

    return grant


@pytest.fixture
def account(make_token, bearer):
    return lambda sub, email="eve@x.org": bearer(make_token(sub=sub, email=email))


async def _grants(session) -> list[tuple]:
    stmt = "SELECT principal_email, principal_subject, role FROM collection_grant ORDER BY 1"
    return [tuple(row) for row in await session.execute(text(stmt))]


async def _creators(session) -> list[str]:
    return list(await session.scalars(text("SELECT provenance->>'created_by' FROM place")))


# --- first use of a grant ----------------------------------------------------


def _upload(client, headers, x: float = 0):
    return client.post("/collections/team/items", headers=headers, json=_square(x))


async def test_only_one_account_wins_the_first_use_of_a_grant(oidc_client, session, team, account):
    await team("eve@x.org", "editor")
    responses = await _overlap(
        session,
        _upload(oidc_client, account("kc-a"), 0),
        _upload(oidc_client, account("kc-b"), 10),
    )
    codes = [response.status_code for response in responses]

    assert sorted(codes) == [201, 403]
    winner = ("kc-a", "kc-b")[codes.index(201)]
    assert await _grants(session) == [("eve@x.org", winner, "editor")]
    assert await _creators(session) == [winner]


async def test_one_account_can_use_a_grant_first_in_two_requests_at_once(
    oidc_client, session, team, account
):
    await team("eve@x.org", "editor")
    responses = await _overlap(
        session, *(_upload(oidc_client, account("kc-a"), x) for x in (0, 10))
    )

    assert [response.status_code for response in responses] == [201, 201]
    assert await _creators(session) == ["kc-a", "kc-a"]


@pytest.mark.parametrize(
    "changes",
    [
        ["UPDATE collection_grant SET role = 'viewer'"],
        ["DELETE FROM collection_grant"],
        ["UPDATE collection_grant SET id = gen_random_uuid(), role = 'viewer'"],
        ["UPDATE collection_grant SET id = gen_random_uuid(), principal_subject = 'kc-b'"],
    ],
    ids=["demoted", "revoked", "recreated_lower", "recreated_for_another_account"],
)
async def test_first_use_is_judged_on_the_grant_as_it_is_now(
    oidc_client, session, team, account, changes
):
    await team("eve@x.org", "editor")
    [response] = await _overlap(session, _upload(oidc_client, account("kc-a")), meanwhile=changes)

    assert response.status_code == 403
    assert await _creators(session) == []


async def test_grant_recreated_during_first_use_is_claimed_like_the_first(
    oidc_client, session, team, account
):
    await team("eve@x.org", "editor")
    [response] = await _overlap(
        session,
        _upload(oidc_client, account("kc-a")),
        meanwhile=["UPDATE collection_grant SET id = gen_random_uuid()"],
    )

    assert response.status_code == 201
    assert await _grants(session) == [("eve@x.org", "kc-a", "editor")]


async def test_refused_upload_does_not_claim_the_grant(oidc_client, session, team, account):
    await team("eve@x.org", "viewer")

    assert (await _upload(oidc_client, account("kc-a"))).status_code == 403
    assert await _grants(session) == [("eve@x.org", None, "viewer")]


# --- the registry race -------------------------------------------------------


class _PrimaryKeyRace(Exception):
    sqlstate = "23505"
    constraint_name = "geoid_registry_pkey"


def _lose_the_first_insert(monkeypatch, meanwhile) -> None:
    """Run ``meanwhile`` and fail the first insert as the loser of the registry race."""
    insert_place = place_repo.insert_place
    attempts = 0

    async def insert(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            await meanwhile()
            raise IntegrityError("INSERT", {}, _PrimaryKeyRace())
        return await insert_place(*args, **kwargs)

    monkeypatch.setattr(place_repo, "insert_place", insert)


async def test_losing_the_registry_race_keeps_the_claim(
    oidc_client, session, team, account, monkeypatch
):
    await team("eve@x.org", "editor")

    async def nothing():
        pass

    _lose_the_first_insert(monkeypatch, nothing)
    first = await _upload(oidc_client, account("kc-a"), 0)
    second = await _upload(oidc_client, account("kc-b"), 10)

    assert (first.status_code, second.status_code) == (201, 403)
    assert await _grants(session) == [("eve@x.org", "kc-a", "editor")]
    assert await _creators(session) == ["kc-a"]


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE collection_grant SET principal_subject = 'kc-b'",
        "UPDATE collection_grant SET role = 'viewer'",
        "DELETE FROM collection_grant",
    ],
    ids=["other_account", "demoted", "revoked"],
)
async def test_retry_after_the_registry_race_is_authorized_again(
    oidc_client, session, team, account, monkeypatch, change
):
    await team("eve@x.org", "editor")

    async def change_the_grant():
        await session.execute(text(change))
        await session.commit()

    _lose_the_first_insert(monkeypatch, change_the_grant)

    assert (await _upload(oidc_client, account("kc-a"))).status_code == 403
    assert await _creators(session) == []


# --- the last owner ----------------------------------------------------------


@pytest.mark.parametrize("action", ["revoke", "demote"])
async def test_two_owners_cannot_be_removed_at_the_same_moment(
    oidc_client, session, team, admin_headers, action
):
    await team("o1@x.org", "owner")
    await team("o2@x.org", "owner")

    def remove(email: str):
        if action == "revoke":
            return oidc_client.delete(f"/collections/team/grants/{email}", headers=admin_headers)
        return oidc_client.post(
            "/collections/team/grants",
            headers=admin_headers,
            json={"email": email, "role": "editor"},
        )

    responses = await _overlap(session, remove("o1@x.org"), remove("o2@x.org"))

    codes = sorted(response.status_code for response in responses)
    assert codes == [204 if action == "revoke" else 201, 409]
    assert sum(role == "owner" for _, _, role in await _grants(session)) == 1


async def test_two_owners_cannot_revoke_each_other(oidc_client, session, team, account):
    await team("o1@x.org", "owner")
    await team("o2@x.org", "owner")
    responses = await _overlap(
        session,
        *(
            oidc_client.delete(
                f"/collections/team/grants/{target}", headers=account(f"kc-{caller}", caller)
            )
            for target, caller in (("o1@x.org", "o2@x.org"), ("o2@x.org", "o1@x.org"))
        ),
    )

    assert sorted(response.status_code for response in responses) == [204, 403]
    assert sum(role == "owner" for _, _, role in await _grants(session)) == 1


# --- grant changes beside a running upload -----------------------------------


async def test_grant_changes_do_not_wait_for_a_first_use_batch(
    oidc_client, team, account, admin_headers, monkeypatch
):
    await team("eve@x.org", "editor")
    await team("old@x.org", "viewer")
    insert_place = place_repo.insert_place
    is_inserting, may_finish = asyncio.Event(), asyncio.Event()

    async def insert_then_pause(*args, **kwargs):
        result = await insert_place(*args, **kwargs)
        is_inserting.set()
        await may_finish.wait()
        return result

    monkeypatch.setattr(place_repo, "insert_place", insert_then_pause)
    batch = {"type": "FeatureCollection", "features": [_square(0)]}
    upload = asyncio.create_task(
        oidc_client.post("/collections/team/items/bulk", headers=account("kc-a"), json=batch)
    )
    try:
        async with asyncio.timeout(5):
            await is_inserting.wait()
            revoked = [
                await oidc_client.delete(f"/collections/team/grants/{email}", headers=admin_headers)
                for email in ("eve@x.org", "old@x.org")
            ]
    finally:
        may_finish.set()
        finished = await upload

    assert [response.status_code for response in revoked] == [204, 204]
    assert finished.status_code == 200
