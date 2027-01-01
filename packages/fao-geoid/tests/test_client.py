"""The online client against an in-memory transport: payloads, chunking, retries, errors."""

from __future__ import annotations

import json
import uuid

import pytest

httpx = pytest.importorskip("httpx")

from fao_geoid import (  # noqa: E402
    APIError,
    Client,
    InvalidGeometryError,
    NotFoundError,
    TransportError,
    mint,
)

pytestmark = pytest.mark.unit

BASE = "https://example.test/geoid"
SQUARE = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
BAD = {"type": "Point", "coordinates": [0, 95]}


def _point(i: int) -> dict:
    return {"type": "Point", "coordinates": [i, 1]}


class FakeAPI:
    """A tiny stand-in for the four public routes; records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        # Served first, in order; None means "answer normally".
        self.script: list[httpx.Response | Exception | None] = []
        self.store: dict[str, dict] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = self.script.pop(0) if self.script else None
        if isinstance(step, Exception):
            raise step
        if step is not None:
            return step
        path = request.url.path.removeprefix("/geoid")
        body = json.loads(request.content) if request.content else None
        if path == "/items":
            return httpx.Response(201, json=self._mint(body))
        if path == "/items/bulk":
            accepted = [{"index": i, **self._mint(f)} for i, f in enumerate(body["features"])]
            summary = {"received": len(accepted), "accepted": len(accepted), "rejected": 0}
            return httpx.Response(
                200, json={"summary": summary, "accepted": accepted, "rejected": []}
            )
        if path == "/bulk_resolve":
            found = [g for g in body["geoids"] if g in self.store]
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [self.store[g] for g in found],
                    "not_found": [g for g in body["geoids"] if g not in self.store],
                },
            )
        geoid = path.lstrip("/")
        if geoid not in self.store:
            return httpx.Response(404, json={"code": 404, "message": "not found"})
        if request.url.params.get("format") == "wkt":
            return httpx.Response(200, text="POINT (1 2)")
        return httpx.Response(200, json=self.store[geoid])

    def _mint(self, feature: dict) -> dict:
        geoid = str(mint(feature["geometry"]))
        self.store[geoid] = {"type": "Feature", "id": geoid, "geometry": feature["geometry"]}
        return {"geoid": geoid, "uri": f"{BASE}/{geoid}", "external_id": feature.get("id")}

    def bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("fao_geoid._client.time.sleep", lambda _s: None)


@pytest.fixture
def api():
    return FakeAPI()


@pytest.fixture
def client(api):
    with httpx.Client(transport=httpx.MockTransport(api)) as http:
        yield Client(BASE, http_client=http, chunk_size=2)


# --- register --------------------------------------------------------------


def test_register_sends_only_type_geometry_and_id_and_matches_offline_mint(client, api):
    feature = {
        "type": "Feature",
        "id": "plot-1",
        "geometry": SQUARE,
        "properties": {"x": 1},
        "bbox": [0, 0, 1, 1],
    }

    result = client.register(feature)

    assert result["geoid"] == str(mint(SQUARE))
    assert result["external_id"] == "plot-1"
    request = api.requests[0]
    assert request.url == f"{BASE}/items"
    assert json.loads(request.content) == {
        "type": "Feature",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]],
        },
        "id": "plot-1",
    }
    assert b" " not in request.content  # compact JSON


def test_register_external_id_overrides_and_null_id_is_dropped(client, api):
    client.register({"type": "Feature", "id": "old", "geometry": SQUARE}, external_id="new")
    client.register({"type": "Feature", "id": None, "geometry": SQUARE})

    assert api.bodies()[0]["id"] == "new"
    assert "id" not in api.bodies()[1]


def test_register_forwards_wkt_verbatim(client, api):
    # Scripted reply: the fake must not parse WKT, which would need the geometry extra.
    api.script.append(httpx.Response(201, json={"geoid": "g", "uri": "u", "external_id": "w"}))

    client.register("POINT (1 2)", external_id="w")

    assert api.bodies() == [{"type": "Feature", "geometry": "POINT (1 2)", "id": "w"}]


@pytest.mark.parametrize(
    "value",
    [BAD, {"type": "Feature", "id": True, "geometry": SQUARE}],
    ids=["out_of_bounds", "bool_id"],
)
def test_register_rejects_locally_without_a_request(client, api, value):
    with pytest.raises(InvalidGeometryError):
        client.register(value)
    assert api.requests == []


# --- register_many ---------------------------------------------------------


def test_register_many_maps_indices_across_chunks_and_local_rejects(client, api):
    values = [_point(0), BAD, _point(2), _point(3), _point(4)]

    report = client.register_many(values)

    assert report["summary"] == {"received": 5, "accepted": 4, "rejected": 1}
    assert [row["index"] for row in report["accepted"]] == [0, 2, 3, 4]
    assert [row["geoid"] for row in report["accepted"]] == [
        str(mint(values[i])) for i in (0, 2, 3, 4)
    ]
    assert report["rejected"][0]["index"] == 1
    assert report["rejected"][0]["reason"] == "schema_invalid"
    assert "latitude out of range" in report["rejected"][0]["detail"]
    assert [len(b["features"]) for b in api.bodies()] == [1, 2, 1]


def test_register_many_maps_server_rejections_back_to_input_positions(client, api):
    api.script.append(
        httpx.Response(
            200,
            json={
                "summary": {"received": 2, "accepted": 1, "rejected": 1},
                "accepted": [{"index": 0, "geoid": "g", "uri": "u", "external_id": None}],
                "rejected": [
                    {"index": 1, "reason": "invalid_geometry", "detail": "x", "external_id": None}
                ],
            },
        )
    )

    report = client.register_many([_point(0), _point(1), BAD])

    assert [r["index"] for r in report["rejected"]] == [1, 2]
    assert [r["reason"] for r in report["rejected"]] == ["invalid_geometry", "schema_invalid"]


def test_register_many_maps_server_indices_past_a_local_reject_in_the_same_chunk(api):
    api.script.append(
        httpx.Response(
            200,
            json={
                "summary": {"received": 2, "accepted": 1, "rejected": 1},
                "accepted": [{"index": 0, "geoid": "g", "uri": "u", "external_id": None}],
                "rejected": [
                    {"index": 1, "reason": "invalid_geometry", "detail": "x", "external_id": None}
                ],
            },
        )
    )
    with httpx.Client(transport=httpx.MockTransport(api)) as http:
        report = Client(BASE, http_client=http, chunk_size=3).register_many(
            [BAD, _point(1), _point(2)]
        )

    assert [r["index"] for r in report["accepted"]] == [1]
    assert [(r["index"], r["reason"]) for r in report["rejected"]] == [
        (0, "schema_invalid"),
        (2, "invalid_geometry"),
    ]


def test_register_many_prepares_each_input_before_reading_the_next(client, api):
    def reused():
        point = {"type": "Point", "coordinates": [1, 1]}
        yield point
        point["coordinates"] = [2, 2]
        yield point

    client.register_many(reused())

    assert [f["geometry"]["coordinates"] for f in api.bodies()[0]["features"]] == [[1, 1], [2, 2]]


def test_register_many_non_json_success_carries_offset_and_partial(client, api):
    api.script += [None, httpx.Response(200, text="<html>proxy</html>")]

    with pytest.raises(APIError) as info:
        client.register_many([_point(0), _point(1), _point(2)])

    assert info.value.status == 200
    assert info.value.offset == 2
    assert info.value.partial["summary"]["accepted"] == 2


def test_register_404_is_an_api_error_not_a_missing_geoid(client, api):
    api.script.append(httpx.Response(404, json={"detail": "collection not found"}))

    with pytest.raises(APIError) as info:
        client.register(SQUARE)

    assert not isinstance(info.value, NotFoundError)


@pytest.mark.parametrize(
    "base_url",
    [
        "https://user:s3cret@example.test/geoid",  # httpx logs request URLs at INFO
        "https://example.test/geoid?tenant=a",
        "https://example.test/geoid#x",
        "https://example.test/geoid?",  # empty components still swallow the route
        "https://example.test/geoid#",
        "https://example.test:abc/geoid",
        "https://example.test:0/geoid",  # httpcore would fall back to 443
        "https://example.test:65536/geoid",
        "example.test/geoid",
    ],
)
def test_base_url_is_an_origin_and_path_prefix_only(base_url):
    with pytest.raises(ValueError, match="base_url"):
        Client(base_url)


@pytest.mark.parametrize(
    ("call", "reply"),
    [
        (lambda c: c.register(SQUARE), httpx.Response(201, json={"detail": "login required"})),
        (
            lambda c: c.resolve(str(mint(SQUARE)), format="wkt"),
            httpx.Response(200, json={"detail": "login required"}),
        ),
        (
            lambda c: c.resolve(str(mint(SQUARE))),
            httpx.Response(200, json={"detail": "login required"}),
        ),
    ],
    ids=["register", "resolve_wkt", "resolve_geojson"],
)
def test_a_success_reply_of_the_wrong_shape_is_an_api_error(client, api, call, reply):
    api.script.append(reply)

    with pytest.raises(APIError, match="unexpected reply"):
        call(client)


@pytest.mark.parametrize(
    ("accepted", "rejected"),
    [
        ([0, -1], []),  # -1 would name the last input
        ([0, 2], []),  # out of range
        ([0], []),  # a submitted row missing
        ([0, 0], []),  # a row twice
        ([0], [True]),  # bool is not an index
    ],
    ids=["negative", "out_of_range", "missing", "duplicate", "bool"],
)
def test_register_many_rejects_reply_indices_that_do_not_cover_the_chunk(
    client, api, accepted, rejected
):
    def row(index):
        return {"index": index, "geoid": "g", "uri": "u", "external_id": None, "reason": "x"}

    api.script += [
        None,
        httpx.Response(
            200,
            json={
                "summary": {},
                "accepted": [row(i) for i in accepted],
                "rejected": [row(i) for i in rejected],
            },
        ),
    ]

    with pytest.raises(APIError, match="unexpected reply") as info:
        client.register_many([_point(0), _point(1), _point(2), _point(3)])

    assert info.value.offset == 2
    assert info.value.partial["summary"]["accepted"] == 2


@pytest.mark.parametrize(
    "body",
    [
        {"type": "FeatureCollection", "features": [], "not_found": "abc"},
        {"type": "FeatureCollection", "features": ["x"], "not_found": []},
        {"type": "FeatureCollection", "features": {}, "not_found": []},
    ],
    ids=["not_found_string", "feature_not_object", "features_not_list"],
)
def test_resolve_many_rejects_a_malformed_reply(client, api, body):
    api.script.append(httpx.Response(200, json=body))

    with pytest.raises(APIError, match="unexpected reply"):
        client.resolve_many([uuid.uuid4()])


def test_resolve_many_rejects_a_reply_that_does_not_partition_the_chunk(client, api):
    first, second = str(uuid.uuid4()), str(uuid.uuid4())

    def collection(features, not_found):
        feature = {"type": "Feature", "id": None, "geometry": None}
        return {
            "type": "FeatureCollection",
            "features": [{**feature, "id": geoid} for geoid in features],
            "not_found": not_found,
        }

    for body in (
        collection([], []),  # every id lost
        collection([], [second, first]),  # reordered
        collection([first], [str(uuid.uuid4())]),  # an unrelated id
        collection([first], [first, second]),  # both lists
    ):
        api.script.append(httpx.Response(200, json=body))
        with pytest.raises(APIError, match="unexpected reply"):
            client.resolve_many([first, second])


@pytest.mark.parametrize(
    "feature",
    [
        {"type": "Feature", "id": "x", "geometry": "invalid"},
        {"type": "Thing", "id": "x", "geometry": None},
        {"type": "Feature", "id": 7, "geometry": None},
    ],
    ids=["geometry_string", "wrong_type", "id_not_string"],
)
def test_resolve_rejects_a_malformed_feature(client, api, feature):
    geoid = str(uuid.uuid4())
    api.script += [
        httpx.Response(200, json=feature),
        httpx.Response(
            200,
            json={
                "type": "FeatureCollection",
                "features": [{**feature, "id": geoid if feature["id"] == "x" else 7}],
                "not_found": [],
            },
        ),
    ]

    with pytest.raises(APIError, match="unexpected reply"):
        client.resolve(geoid)
    with pytest.raises(APIError, match="unexpected reply"):
        client.resolve_many([geoid])


def test_register_rejects_a_reply_without_a_geoid(client, api):
    api.script += [
        httpx.Response(201, json={"geoid": None, "uri": "u", "external_id": None}),
        httpx.Response(
            200,
            json={"summary": {}, "accepted": [{"index": 0}], "rejected": []},
        ),
    ]

    with pytest.raises(APIError, match="unexpected reply"):
        client.register(SQUARE)
    with pytest.raises(APIError, match="unexpected reply"):
        client.register_many([SQUARE])


def test_resolve_wkt_accepts_any_case_of_text_plain_only(client, api):
    geoid = str(mint(SQUARE))
    api.script += [
        httpx.Response(
            200, text="POINT (1 2)", headers={"Content-Type": "Text/Plain; charset=utf-8"}
        ),
        httpx.Response(200, text="POINT (1 2)", headers={"Content-Type": "text/plaintext"}),
    ]

    assert client.resolve(geoid, format="wkt") == "POINT (1 2)"
    with pytest.raises(APIError, match="unexpected reply"):
        client.resolve(geoid, format="wkt")


@pytest.fixture
def raising_client(api):
    """A caller-owned client whose response hook raises on error statuses."""
    hooks = {"response": [lambda response: response.raise_for_status()]}
    with httpx.Client(transport=httpx.MockTransport(api), event_hooks=hooks) as http:
        yield Client(BASE, http_client=http)


def test_a_raise_for_status_hook_still_gives_not_found(raising_client):
    with pytest.raises(NotFoundError) as info:
        raising_client.resolve(uuid.uuid4())
    assert info.value.body == {"code": 404, "message": "not found"}


def test_a_raise_for_status_hook_on_an_unread_404_gives_not_found_without_a_body(
    raising_client, api
):
    class Unread(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"code": 404}'

    api.script.append(httpx.Response(404, stream=Unread()))

    with pytest.raises(NotFoundError) as info:
        raising_client.resolve(uuid.uuid4())
    assert info.value.body == ""  # httpx closed the unread stream when the hook raised


def test_a_404_from_an_auth_request_is_not_a_missing_geoid(api):
    class TokenAuth(httpx.Auth):
        def auth_flow(self, request):
            yield httpx.Request("POST", "https://example.test/token")  # answered 404
            yield request

    hooks = {"response": [lambda response: response.raise_for_status()]}
    transport = httpx.MockTransport(api)
    with (
        httpx.Client(transport=transport, event_hooks=hooks, auth=TokenAuth()) as http,
        pytest.raises(TransportError),
    ):
        Client(BASE, http_client=http, retries=0).resolve(uuid.uuid4())


def test_a_raise_for_status_hook_still_retries(raising_client, api):
    api.script.append(httpx.Response(503))

    raising_client.register(SQUARE)

    assert len(api.requests) == 2


def test_register_many_wrong_shape_reply_carries_offset_and_partial(client, api):
    api.script += [None, httpx.Response(200, json={"detail": "login required"})]

    with pytest.raises(APIError) as info:
        client.register_many([_point(0), _point(1), _point(2)])

    assert info.value.offset == 2
    assert info.value.partial["summary"]["accepted"] == 2


def test_resolve_many_wrong_shape_reply_carries_offset(client, api):
    api.script.append(httpx.Response(200, json={"detail": "login required"}))

    with pytest.raises(APIError) as info:
        client.resolve_many([uuid.uuid4()])

    assert info.value.offset == 0


def test_register_many_undecodable_reply_carries_offset_and_partial(client, api):
    api.script += [None, httpx.DecodingError("bad gzip")]

    with pytest.raises(TransportError) as info:
        client.register_many([_point(0), _point(1), _point(2)])

    assert info.value.offset == 2
    assert len(api.requests) == 2  # a decoding error is not retried


@pytest.mark.parametrize(
    ("retry_after", "expected"),
    [("5", 5.0), ("600", 60.0), ("soon", None)],
    ids=["seconds", "capped", "invalid_falls_back"],
)
def test_429_waits_for_retry_after(client, api, monkeypatch, retry_after, expected):
    sleeps: list[float] = []
    monkeypatch.setattr("fao_geoid._client.time.sleep", sleeps.append)
    api.script.append(httpx.Response(429, headers={"Retry-After": retry_after}))

    client.register(SQUARE)

    if expected is None:
        assert 0 < sleeps[0] <= 0.5
    else:
        assert sleeps == [expected]


def test_429_waits_until_a_retry_after_date(client, api, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from email.utils import format_datetime

    sleeps: list[float] = []
    monkeypatch.setattr("fao_geoid._client.time.sleep", sleeps.append)
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)
    api.script.append(httpx.Response(429, headers={"Retry-After": when}))

    client.register(SQUARE)

    assert 25 < sleeps[0] <= 30


def test_register_many_skips_http_for_a_chunk_of_local_rejects(client, api):
    report = client.register_many([BAD, BAD, _point(2)])

    assert report["summary"] == {"received": 3, "accepted": 1, "rejected": 2}
    assert len(api.requests) == 1


def test_register_many_accepts_a_feature_collection(client):
    collection = {
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "geometry": SQUARE}],
    }
    assert client.register_many(collection)["summary"]["accepted"] == 1


def test_empty_batches_make_no_request(client, api):
    assert client.register_many([]) == {
        "summary": {"received": 0, "accepted": 0, "rejected": 0},
        "accepted": [],
        "rejected": [],
    }
    assert client.resolve_many([]) == {"type": "FeatureCollection", "features": [], "not_found": []}
    assert api.requests == []


def test_register_many_failure_carries_offset_and_committed_partial(client, api):
    api.script += [None, httpx.Response(422, json={"detail": "bad"})]

    with pytest.raises(APIError) as info:
        client.register_many([_point(0), _point(1), _point(2), _point(3)])

    assert info.value.status == 422
    assert info.value.offset == 2
    assert info.value.partial["summary"] == {"received": 2, "accepted": 2, "rejected": 0}
    assert [r["index"] for r in info.value.partial["accepted"]] == [0, 1]


def test_register_many_timeout_carries_offset_and_partial(client, api):
    api.script += [None] + [httpx.ReadTimeout("slow")] * 3

    with pytest.raises(TransportError) as info:
        client.register_many([_point(0), _point(1), _point(2)])

    assert info.value.offset == 2
    assert info.value.partial["summary"]["accepted"] == 2
    assert isinstance(info.value.__cause__, httpx.ReadTimeout)


# --- resolve ---------------------------------------------------------------


def test_resolve_returns_the_feature_or_wkt(client, api):
    geoid = client.register(SQUARE)["geoid"]

    assert client.resolve(geoid)["id"] == geoid
    assert client.resolve(uuid.UUID(geoid), format="wkt") == "POINT (1 2)"
    assert api.requests[-1].url.params["format"] == "wkt"


def test_resolve_unknown_geoid_raises_not_found(client):
    with pytest.raises(NotFoundError) as info:
        client.resolve(uuid.uuid4())
    assert info.value.status == 404


def test_resolve_rejects_a_malformed_id_without_a_request(client, api):
    with pytest.raises(ValueError, match="not a geoid"):
        client.resolve("nope")
    assert api.requests == []


def test_resolve_many_dedups_chunks_and_keeps_first_request_order(client, api):
    a, b = (client.register(_point(i))["geoid"] for i in (1, 2))
    unknown = str(uuid.uuid4())
    api.requests.clear()

    result = client.resolve_many([b, a, b, unknown])

    assert [f["id"] for f in result["features"]] == [b, a]
    assert result["not_found"] == [unknown]
    assert [body["geoids"] for body in api.bodies()] == [[b, a], [unknown]]


def test_resolve_many_validates_every_id_first(client, api):
    with pytest.raises(ValueError, match="input 2"):
        client.resolve_many([str(uuid.uuid4()), str(uuid.uuid4()), "nope"])  # past chunk 1
    assert api.requests == []


def test_resolve_many_error_offset_is_the_original_input_position(client, api):
    ids = [str(uuid.uuid4()) for _ in range(3)]
    api.script += [
        httpx.Response(
            200, json={"type": "FeatureCollection", "features": [], "not_found": ids[:2]}
        ),
        httpx.Response(413, json={"detail": "too many"}),
    ]

    with pytest.raises(APIError) as info:
        client.resolve_many([ids[0], ids[0], ids[1], ids[2]])

    assert info.value.offset == 3
    assert info.value.partial["not_found"] == ids[:2]
    assert info.value.__cause__ is None


# --- retries ---------------------------------------------------------------


def test_429_then_success_makes_two_requests(client, api):
    api.script.append(httpx.Response(429))

    client.register(SQUARE)

    assert len(api.requests) == 2


@pytest.mark.parametrize("status", [413, 422, 400, 500])
def test_non_retryable_status_makes_one_request(client, api, status):
    api.script.append(httpx.Response(status, json={"detail": "no"}))

    with pytest.raises(APIError) as info:
        client.register(SQUARE)

    assert info.value.status == status
    assert len(api.requests) == 1


def test_retryable_status_gives_up_after_retries(client, api):
    api.script += [httpx.Response(503)] * 3

    with pytest.raises(APIError) as info:
        client.register(SQUARE)

    assert info.value.status == 503
    assert len(api.requests) == 3


def test_transport_errors_are_retried_then_raised(client, api):
    api.script += [httpx.ConnectError("down")] * 3

    with pytest.raises(TransportError):
        client.register(SQUARE)
    assert len(api.requests) == 3


def test_transport_error_then_success(client, api):
    api.script.append(httpx.ReadTimeout("slow"))

    assert client.register(SQUARE)["geoid"] == str(mint(SQUARE))
    assert len(api.requests) == 2


# --- construction and ownership --------------------------------------------


@pytest.mark.parametrize("chunk_size", [0, 4001])
def test_chunk_size_is_bounded(chunk_size):
    with pytest.raises(ValueError, match="chunk_size"):
        Client(BASE, chunk_size=chunk_size)


def test_close_leaves_a_caller_owned_http_client_open(api):
    http = httpx.Client(transport=httpx.MockTransport(api))
    with Client(BASE, http_client=http):
        pass
    assert not http.is_closed
    http.close()


def test_close_closes_the_pool_it_created():
    client = Client(BASE)
    client.close()
    assert client._http.is_closed
