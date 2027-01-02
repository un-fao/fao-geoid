"""Every database error an upload can meet, with the answer a single and a bulk POST give.

PostgreSQL raises each error for real, in the request's own transaction, just before the
insert of the feature whose id is ``bad``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import pytest
from asyncpg.exceptions import (
    AdminShutdownError,
    CannotConnectNowError,
    ConnectionFailureError,
    CrashShutdownError,
    DeadlockDetectedError,
    PostgresError,
)
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from geoid.domain.geometry_identity import DEGENERATE_MESSAGE
from geoid.models import (
    PK_GEOID_REGISTRY,
    PK_PLACE,
    UQ_GEOID_REGISTRY_GEOM_HASH,
    UQ_PLACE_EXTERNAL_ID,
)
from geoid.repositories import place_repo
from geoid.schemas.place import LATTICE_OVERFLOW_MESSAGE

pytestmark = pytest.mark.integration

_UNPARSEABLE = "unparseable GeoJSON geometry"
_SINGLE_PARSE_LOG = "geometry rejected: ST_GeomFromGeoJSON parse failure"
_BULK_PARSE_LOG = "bulk feature 1 rejected: ST_GeomFromGeoJSON parse failure"
_RACE_LOG = "insert lost the registry unique race on {}; retrying once"
_RETRY_LATER = {"code": 503, "message": "database temporarily unavailable; retry shortly"}


@dataclass(frozen=True)
class _Case:
    """``single`` is the status and body (None: a bare 500). ``bulk`` is the same for a
    refused batch, or the rejected row as (reason, detail)."""

    name: str
    sqlstate: str
    single: tuple[int, dict[str, Any] | None]
    bulk: tuple[int, dict[str, Any] | None] | tuple[str, str | None]
    constraint: str = ""
    single_logs: list[str] = field(default_factory=list)
    bulk_logs: list[str] = field(default_factory=list)


def _geometry_rejected(reason: str) -> tuple[int, dict[str, Any]]:
    message = "geometry rejected (reject-don't-repair)"
    return 422, {"code": 422, "message": message, "reason": reason}


def _conflict(message: str, constraint: str) -> tuple[int, dict[str, Any]]:
    return 409, {"code": 409, "message": message, "constraint": constraint}


def _unclassified(constraint: str | None, sqlstate: str) -> str:
    return f"unclassified integrity violation: constraint={constraint!r} sqlstate={sqlstate!r}"


def _lost(error: type[PostgresError], route: str) -> str:
    problem = f"database transaction lost (sqlstate {error.sqlstate}) on POST {route}"
    return f"{problem}: {error}: raised by the test"


_SINGLE_ROUTE = "/collections/{collection_id}/items"
_BULK_ROUTE = f"{_SINGLE_ROUTE}/bulk"
_BARE_500 = (500, None)
_INTERNAL_500 = (500, {"code": 500, "message": "internal error"})
_NUL_422 = (422, {"code": 422, "message": "invalid characters in input (NUL)"})

_CASES = [
    _Case(
        "external-id-taken",
        "23505",
        _conflict("external_id already exists in this collection", UQ_PLACE_EXTERNAL_ID),
        ("external_id_conflict", "external_id already exists in this collection"),
        UQ_PLACE_EXTERNAL_ID,
    ),
    _Case(
        "place-key-taken",
        "23505",
        _conflict("geoid already exists", PK_PLACE),
        ("geoid_conflict", None),
        PK_PLACE,
    ),
    _Case(
        "registry-race-lost-twice-on-the-key",
        "23505",
        _conflict("geoid already exists", PK_GEOID_REGISTRY),
        ("geoid_conflict", None),
        PK_GEOID_REGISTRY,
        [_RACE_LOG.format(PK_GEOID_REGISTRY)],
        [_RACE_LOG.format(PK_GEOID_REGISTRY)],
    ),
    _Case(
        "registry-race-lost-twice-on-the-hash",
        "23505",
        _conflict("identical geometry already exists in the catalog", UQ_GEOID_REGISTRY_GEOM_HASH),
        (
            "internal_error",
            f"integrity constraint violation ({UQ_GEOID_REGISTRY_GEOM_HASH})",
        ),
        UQ_GEOID_REGISTRY_GEOM_HASH,
        [
            _RACE_LOG.format(UQ_GEOID_REGISTRY_GEOM_HASH),
            "geom_hash 409 served from the IntegrityError backstop "
            "(the idempotent dedup path should have handled it)",
        ],
        [
            _RACE_LOG.format(UQ_GEOID_REGISTRY_GEOM_HASH),
            _unclassified(UQ_GEOID_REGISTRY_GEOM_HASH, "23505"),
        ],
    ),
    _Case(
        "geometry-check",
        "23514",
        _geometry_rejected("Valid Geometry"),
        ("invalid_geometry", "Valid Geometry"),
        "ck_place_geom_is_valid",
    ),
    _Case(
        "missing-value",
        "23502",
        _INTERNAL_500,
        ("internal_error", "integrity constraint violation (23502)"),
        single_logs=[_unclassified(None, "23502")],
        bulk_logs=[_unclassified(None, "23502")],
    ),
    _Case(
        "missing-collection",
        "23503",
        _INTERNAL_500,
        ("internal_error", "integrity constraint violation (place_collection_id_fkey)"),
        "place_collection_id_fkey",
        [_unclassified("place_collection_id_fkey", "23503")],
        [_unclassified("place_collection_id_fkey", "23503")],
    ),
    _Case(
        "degenerate-on-the-lattice",
        "GD001",
        _geometry_rejected(DEGENERATE_MESSAGE),
        ("invalid_geometry", DEGENERATE_MESSAGE),
    ),
    _Case(
        "lattice-overflow",
        "22003",
        _geometry_rejected(LATTICE_OVERFLOW_MESSAGE),
        ("invalid_geometry", LATTICE_OVERFLOW_MESSAGE),
    ),
    _Case(
        "postgis-internal-error",
        "XX000",
        _geometry_rejected(_UNPARSEABLE),
        ("invalid_geometry", _UNPARSEABLE),
        single_logs=[_SINGLE_PARSE_LOG],
        bulk_logs=[_BULK_PARSE_LOG],
    ),
    _Case(
        "postgis-bad-parameter",
        "22023",
        _geometry_rejected(_UNPARSEABLE),
        ("invalid_geometry", _UNPARSEABLE),
        single_logs=[_SINGLE_PARSE_LOG],
        bulk_logs=[_BULK_PARSE_LOG],
    ),
    _Case(
        "id-too-long-for-its-index",
        "54000",
        (422, {"code": 422, "message": "external_id is too long for this collection"}),
        ("schema_invalid", "external_id is too long for this collection"),
        UQ_PLACE_EXTERNAL_ID,
    ),
    _Case("other-program-limit", "54000", _BARE_500, _BARE_500),
    _Case("nul-byte", "22021", _NUL_422, _NUL_422),
    *(
        _Case(
            name,
            error.sqlstate,
            (503, _RETRY_LATER),
            (503, _RETRY_LATER),
            single_logs=[_lost(error, _SINGLE_ROUTE)],
            bulk_logs=[_lost(error, _BULK_ROUTE)],
        )
        for name, error in [
            ("deadlock", DeadlockDetectedError),
            ("server-stopping", AdminShutdownError),
            ("server-crashed", CrashShutdownError),
            ("server-starting", CannotConnectNowError),
            ("connection-failure", ConnectionFailureError),
        ]
    ),
    *(
        _Case(name, sqlstate, _BARE_500, _BARE_500)
        for name, sqlstate in [
            ("serialization-failure", "40001"),
            ("statement-timeout", "57014"),
            ("lock-timeout", "55P03"),
            ("read-only-database", "25006"),
            ("disk-full", "53100"),
            ("missing-function", "42883"),
            ("no-permission", "42501"),
            ("other-data-error", "22P02"),
        ]
    ),
]


def _feature(x: float, feature_id: str) -> dict[str, Any]:
    geometry = {"type": "Point", "coordinates": [x, 1]}
    return {"type": "Feature", "id": feature_id, "geometry": geometry}


@pytest.fixture
async def quiet_client(client):
    """The same app, answering a bare 500 instead of raising into the test."""
    transport = ASGITransport(app=client._transport.app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


@pytest.fixture
def raise_on_bad(monkeypatch):
    insert_place = place_repo.insert_place

    def _arm(*errors: tuple[str, str]) -> None:
        """Raise these (SQLSTATE, constraint) on the attempts to store the bad feature.

        The last one repeats; an empty SQLSTATE lets the attempt through.
        """
        pending = list(errors)

        async def _insert(session, **kwargs):
            if kwargs["external_id"] == "bad":
                sqlstate, constraint = pending.pop(0) if len(pending) > 1 else pending[0]
                if sqlstate:
                    using = f"ERRCODE = '{sqlstate}'"
                    if constraint:
                        using += f", CONSTRAINT = '{constraint}'"
                    raise_error = f"RAISE EXCEPTION 'raised by the test' USING {using};"
                    await session.execute(text(f"DO $$ BEGIN {raise_error} END $$"))
            return await insert_place(session, **kwargs)

        monkeypatch.setattr(place_repo, "insert_place", _insert)

    return _arm


async def _stored_ids(session) -> list[str]:
    return list(await session.scalars(text("SELECT external_id FROM place ORDER BY external_id")))


def _assert_answer(response, expected: tuple[int, dict[str, Any] | None]) -> None:
    status, body = expected
    assert response.status_code == status, response.text
    if body is None:
        assert response.text == "Internal Server Error"
    else:
        assert response.json() == body
    assert response.headers.get("Retry-After") == ("5" if status == 503 else None)


def _messages(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name.startswith("geoid.")]


@pytest.mark.parametrize("case", _CASES, ids=lambda case: case.name)
async def test_single_upload(quiet_client, session, ext_collection, raise_on_bad, caplog, case):
    raise_on_bad((case.sqlstate, case.constraint))
    with caplog.at_level(logging.WARNING, logger="geoid"):
        url = f"/collections/{ext_collection}/items"
        response = await quiet_client.post(url, json=_feature(1, "bad"))

    _assert_answer(response, case.single)
    assert _messages(caplog) == case.single_logs
    assert await _stored_ids(session) == []


@pytest.mark.parametrize("case", _CASES, ids=lambda case: case.name)
async def test_bulk_upload(quiet_client, session, ext_collection, raise_on_bad, caplog, case):
    raise_on_bad((case.sqlstate, case.constraint))
    features = [_feature(0, "a"), _feature(1, "bad"), _feature(2, "c")]
    with caplog.at_level(logging.WARNING, logger="geoid"):
        response = await quiet_client.post(
            f"/collections/{ext_collection}/items/bulk",
            json={"type": "FeatureCollection", "features": features},
        )

    assert _messages(caplog) == case.bulk_logs
    if isinstance(case.bulk[0], int):
        _assert_answer(response, case.bulk)
        assert await _stored_ids(session) == []
        return
    reason, detail = case.bulk
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["rejected"] == [
        {"index": 1, "reason": reason, "detail": detail, "external_id": "bad"}
    ]
    assert [row["index"] for row in report["accepted"]] == [0, 2]
    assert await _stored_ids(session) == ["a", "c"]


# --- the one retry after a lost registry race ---------------------------------

_RACE = ("23505", PK_GEOID_REGISTRY)


@pytest.mark.parametrize(
    ("second", "single", "bulk"),
    [
        pytest.param(("", ""), 201, None, id="stored"),
        pytest.param(
            ("23514", "ck_place_geom_is_valid"),
            (
                422,
                {
                    "code": 422,
                    "message": "geometry violates a database check "
                    "(supported-type / not-empty / ST_IsValid)",
                    "constraint": "ck_place_geom_is_valid",
                },
            ),
            ("invalid_geometry", "Valid Geometry"),
            id="geometry-check",
        ),
        pytest.param(("XX000", ""), _BARE_500, _BARE_500, id="postgis-internal-error"),
        pytest.param(("GD001", ""), _BARE_500, _BARE_500, id="degenerate-on-the-lattice"),
        pytest.param(("54000", UQ_PLACE_EXTERNAL_ID), _BARE_500, _BARE_500, id="id-too-long"),
        pytest.param(("40P01", ""), (503, _RETRY_LATER), (503, _RETRY_LATER), id="deadlock"),
    ],
)
async def test_error_on_the_retry(
    quiet_client, session, ext_collection, raise_on_bad, second, single, bulk
):
    url = f"/collections/{ext_collection}/items"
    batch = {"type": "FeatureCollection", "features": [_feature(1, "bad"), _feature(2, "c")]}

    raise_on_bad(_RACE, second)
    response = await quiet_client.post(f"{url}/bulk", json=batch)
    if bulk is None or isinstance(bulk[0], str):
        assert response.status_code == 200, response.text
        rejected = [(row["reason"], row["detail"]) for row in response.json()["rejected"]]
        assert rejected == ([] if bulk is None else [bulk])
        assert await _stored_ids(session) == (["bad", "c"] if bulk is None else ["c"])
    else:
        _assert_answer(response, bulk)
        assert await _stored_ids(session) == []

    raise_on_bad(_RACE, second)
    response = await quiet_client.post(url, json=_feature(1, "bad"))
    if single == 201:
        assert response.status_code == 201, response.text
    else:
        _assert_answer(response, single)
