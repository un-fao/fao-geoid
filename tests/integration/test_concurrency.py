"""Stress/correctness: dedup must stay race-free under concurrent identical POSTs."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text

from geoid.repositories import collection_repo, place_repo
from geoid.schemas.place import PlaceCreate, geometry_to_geojson

pytestmark = pytest.mark.integration

_BLOCKED_BY_ME = text(
    "SELECT count(*) FROM pg_locks WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
)


async def test_concurrent_identical_posts_converge_to_one_geoid(client, session, unit_square_ccw):
    """K simultaneous POSTs of the SAME geometry → one row, K identical 201s.

    Exercises the arbiter CTE (registry ON CONFLICT DO NOTHING + incumbent-lookup)
    race: one arbiter insert wins and writes the place row; the rest see the
    conflict swallowed and return that winner's geoid. Since the mint is
    idempotent every caller gets the same 201 body — a stronger identity assertion
    than the old one-201-plus-losers split. The invariant is one place row total.
    """
    k = 16
    responses = await asyncio.gather(
        *[client.post("/collections/public/items", json=unit_square_ccw) for _ in range(k)]
    )

    # Assert statuses BEFORE reading geoids so a stray 500 surfaces with its body,
    # not as an opaque KeyError on a missing "geoid" key.
    offenders = [(r.status_code, r.json()) for r in responses if r.status_code != 201]
    assert not offenders, f"unexpected statuses: {offenders}"

    bodies = [r.json() for r in responses]
    assert all(body == bodies[0] for body in bodies), f"bodies diverged: {bodies}"
    assert bodies[0]["geoid"]

    place_count = (await session.execute(text("SELECT count(*) FROM place"))).scalar_one()
    registry_count = (
        await session.execute(text("SELECT count(*) FROM geoid_registry"))
    ).scalar_one()
    changelog_count = (await session.execute(text("SELECT count(*) FROM change_log"))).scalar_one()
    assert place_count == 1
    assert registry_count == 1
    assert changelog_count == 1


async def test_concurrent_distinct_posts_all_mint(client, session):
    """K simultaneous POSTs of DISTINCT geometries → K distinct geoids, K rows."""
    k = 16

    def square(i: int) -> dict:
        x = -150 + i  # distinct, well-separated
        return {
            "type": "Feature",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[x, 0], [x + 0.5, 0], [x + 0.5, 0.5], [x, 0.5], [x, 0]]],
            },
            "properties": {},
        }

    responses = await asyncio.gather(
        *[client.post("/collections/public/items", json=square(i)) for i in range(k)]
    )
    assert all(r.status_code == 201 for r in responses)
    assert len({r.json()["geoid"] for r in responses}) == k
    place_count = (await session.execute(text("SELECT count(*) FROM place"))).scalar_one()
    assert place_count == k


async def _insert_uncommitted(session, feature: dict) -> place_repo.InsertResult:
    public = await collection_repo.get_by_slug(session, "public")
    return await place_repo.insert_place(
        session,
        collection_id=public.id,
        geojson=geometry_to_geojson(PlaceCreate.model_validate(feature)),
        external_id=None,
        provenance={},
        originating_instance=None,
    )


async def _until_blocked_by(session) -> None:
    for _ in range(200):
        if await session.scalar(_BLOCKED_BY_ME):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the upload was expected to wait for the open transaction")


async def _upload(client, kind: str, feature: dict) -> str:
    """Upload one feature through the single or the bulk route and return its geoid."""
    if kind == "single":
        resp = await client.post("/collections/public/items", json=feature)
        assert resp.status_code == 201, resp.text
        return resp.json()["geoid"]
    resp = await client.post(
        "/collections/public/items/bulk",
        json={"type": "FeatureCollection", "features": [feature]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["rejected"] == []
    return resp.json()["accepted"][0]["geoid"]


@pytest.fixture
def rereads(monkeypatch) -> list[str | None]:
    """What each re-read of an incumbent's collection returned."""
    seen: list[str | None] = []
    resolve_incumbent = place_repo._resolve_incumbent

    async def _recorded(*args, **kwargs):
        seen.append(await resolve_incumbent(*args, **kwargs))
        return seen[-1]

    monkeypatch.setattr(place_repo, "_resolve_incumbent", _recorded)
    return seen


@pytest.mark.parametrize("winner", ["plain", "savepoint"])
@pytest.mark.parametrize("loser", ["single", "bulk"])
async def test_loser_finds_the_winner_that_commits_while_it_waits(
    client, session, unit_square_ccw, rereads, winner, loser
):
    """The loser's snapshot predates the commit, so it must re-read, and one read finds it."""
    if winner == "savepoint":  # the bulk route inserts like this
        async with session.begin_nested():
            won = await _insert_uncommitted(session, unit_square_ccw)
    else:
        won = await _insert_uncommitted(session, unit_square_ccw)
    assert won.created

    async with asyncio.TaskGroup() as tasks:
        upload = tasks.create_task(_upload(client, loser, unit_square_ccw))
        await _until_blocked_by(session)
        await session.commit()

    assert upload.result() == str(won.geoid)
    assert rereads == ["public"]
    assert await session.scalar(text("SELECT count(*) FROM place")) == 1


@pytest.mark.parametrize("undone", ["transaction", "savepoint"])
@pytest.mark.parametrize("waiter", ["single", "bulk"])
async def test_waiting_upload_mints_when_the_first_one_rolls_back(
    client, session, unit_square_ccw, rereads, undone, waiter
):
    """An undone insert leaves no incumbent: the upload that waited for it is the first mint."""
    savepoint = await session.begin_nested()
    first = await _insert_uncommitted(session, unit_square_ccw)

    async with asyncio.TaskGroup() as tasks:
        upload = tasks.create_task(_upload(client, waiter, unit_square_ccw))
        await _until_blocked_by(session)
        await (session if undone == "transaction" else savepoint).rollback()

    assert upload.result() == str(first.geoid)
    assert rereads == []
    assert await session.scalar(text("SELECT count(*) FROM place")) == 1
    assert await session.scalar(text("SELECT count(*) FROM geoid_registry")) == 1


async def test_resolve_incumbent_gives_up_after_one_read(session, monkeypatch, unit_square_ccw):
    reads = []
    execute = session.execute

    async def _counted(*args, **kwargs):
        reads.append(args)
        return await execute(*args, **kwargs)

    monkeypatch.setattr(session, "execute", _counted)
    geojson = geometry_to_geojson(PlaceCreate.model_validate(unit_square_ccw))
    assert await place_repo._resolve_incumbent(session, geojson) is None
    assert len(reads) == 1


async def test_resolve_incumbent_returns_committed_collection(client, session, unit_square_ccw):
    """The incumbent-recovery helper reads back the incumbent's slug once visible.

    Covers ``_resolve_incumbent``'s success path deterministically (no race): mint
    a place via the API (committed), then call the helper directly — it must return
    the incumbent's collection slug from the now-visible registry row. The
    concurrent path only reaches this helper when the in-statement LEFT JOIN
    missed; without it that window would raise spurious 500s from the drift guard.
    """
    assert (await client.post("/collections/public/items", json=unit_square_ccw)).status_code == 201

    geojson = geometry_to_geojson(PlaceCreate.model_validate(unit_square_ccw))
    assert await place_repo._resolve_incumbent(session, geojson) == "public"
