"""The online client: resolve and register through the public GeoID API.

It never talks to the database. The server validates, deduplicates, computes the
authoritative hash, records provenance and commits; a received 201/200 means the
write is committed.
"""

from __future__ import annotations

import json
import math
import random
import time
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from itertools import islice
from typing import Any, Literal
from uuid import UUID

try:
    import httpx
except ImportError as exc:  # pragma: no cover - exercised in an install without [http]
    raise ImportError("fao_geoid.Client needs httpx: pip install 'fao-geoid[http]'") from exc

from fao_geoid import __version__, _inputs
from fao_geoid._inputs import GeometryLike, ManyGeometries
from fao_geoid._types import (
    APIError,
    BulkReport,
    Feature,
    InvalidGeometryError,
    MintResponse,
    NotFoundError,
    ResolveResponse,
    TransportError,
)

MAX_CHUNK_SIZE = 4000
# 429 is the only 4xx worth retrying; every other 4xx is the request's own fault.
_RETRY_STATUSES = frozenset({429, 502, 503, 504})
_BACKOFF_BASE_S = 0.5
_BACKOFF_CAP_S = 8.0
_RETRY_AFTER_CAP_S = 60.0


class Client:
    """A client for one GeoID deployment, e.g. ``Client("https://example.org/geoid")``.

    ``base_url`` is an http(s) origin plus any path prefix, with no credentials, query
    or fragment. Batches are sent sequentially in chunks of ``chunk_size`` (1-4000).
    Transport errors and 429/502/503/504 are retried ``retries`` times with jittered
    backoff, or after a ``Retry-After`` delay (capped at 60 s); retrying is safe
    because registering is idempotent. ``http_client`` (for authentication, proxies,
    custom TLS or tests) stays owned by the caller: :meth:`close` closes only a pool
    this client created.
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 600.0,
        chunk_size: int = 1000,
        retries: int = 2,
        http_client: httpx.Client | None = None,
    ) -> None:
        if not 1 <= chunk_size <= MAX_CHUNK_SIZE:
            raise ValueError(f"chunk_size must be between 1 and {MAX_CHUNK_SIZE}, got {chunk_size}")
        if retries < 0:
            raise ValueError(f"retries must be >= 0, got {retries}")
        try:
            url = httpx.URL(base_url)
        except httpx.InvalidURL:
            raise ValueError("base_url is not a valid URL") from None
        # httpx logs every request URL at INFO, so credentials never go in the URL. A bare
        # "?" or "#" would swallow the appended route, so the delimiters are rejected too.
        if url.userinfo or "?" in base_url or "#" in base_url:
            raise ValueError(
                "base_url must not carry credentials, a query or a fragment;"
                " pass an http_client configured for authentication"
            )
        if url.scheme not in ("http", "https") or not url.host:
            raise ValueError(f"base_url must be an http(s) URL with a host, got {base_url!r}")
        if url.port is not None and not 1 <= url.port <= 65535:
            raise ValueError(f"base_url port must be between 1 and 65535, got {url.port}")
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._chunk_size = chunk_size
        self._retries = retries
        self._owns_http = http_client is None
        if http_client is None:
            http_client = httpx.Client(headers={"User-Agent": f"fao-geoid/{__version__}"})
        self._http = http_client

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    # --- resolve -------------------------------------------------------------

    def resolve(
        self, geoid: UUID | str, *, format: Literal["geojson", "wkt"] = "geojson"
    ) -> Feature | str:
        """The registered feature (GeoJSON dict) or its geometry as WKT text.

        Raises :class:`NotFoundError` for an unknown geoid.
        """
        if format not in ("geojson", "wkt"):
            raise ValueError(f"format must be 'geojson' or 'wkt', got {format!r}")
        path = f"/{_uuid(geoid)}"
        try:
            response = self._request("GET", path, params={"format": format})
        except APIError as exc:
            if exc.status == 404:
                raise NotFoundError(str(exc), status=exc.status, body=exc.body) from exc
            raise
        if format == "geojson":
            feature = self._json("GET", path, response)
            if not _is_feature(feature):
                raise _unexpected("GET", f"{self._base_url}{path}", response)
            return feature
        media_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if media_type != "text/plain":
            raise _unexpected("GET", f"{self._base_url}{path}", response)
        return response.text

    def resolve_many(self, geoids: Iterable[UUID | str]) -> ResolveResponse:
        """Resolve many geoids: ``{type, features, not_found}``, in first-request order.

        Every id is checked before any request; duplicates are resolved once.
        """
        first_position: dict[str, int] = {}
        for position, geoid in enumerate(geoids):
            try:
                first_position.setdefault(_uuid(geoid), position)
            except ValueError as exc:
                raise ValueError(f"input {position}: {exc}") from exc
        result: ResolveResponse = {"type": "FeatureCollection", "features": [], "not_found": []}
        unique = list(first_position)
        for start in range(0, len(unique), self._chunk_size):
            chunk = unique[start : start + self._chunk_size]
            try:
                response = self._request("POST", "/bulk_resolve", payload={"geoids": chunk})
                body = self._json("POST", "/bulk_resolve", response, "features", "not_found")
                if not _is_resolve_reply(body, chunk):
                    raise _unexpected("POST", f"{self._base_url}/bulk_resolve", response)
            except (APIError, TransportError) as exc:
                raise _with_progress(exc, first_position[chunk[0]], result) from exc
            result["features"].extend(body["features"])
            result["not_found"].extend(body["not_found"])
        return result

    # --- register ------------------------------------------------------------

    def register(self, value: GeometryLike, *, external_id: str | None = None) -> MintResponse:
        """Register one geometry and return ``{geoid, uri, external_id}`` (201).

        Structured inputs are checked locally first (:class:`InvalidGeometryError`);
        WKT text is sent verbatim and validated by the server.
        """
        payload = _inputs.prepare_feature(value, external_id=external_id)
        response = self._request("POST", "/items", payload=payload)
        body = self._json("POST", "/items", response, "geoid")
        if not isinstance(body["geoid"], str):
            raise _unexpected("POST", f"{self._base_url}/items", response)
        return body

    def register_many(self, values: ManyGeometries) -> BulkReport:
        """Register many inputs; one merged report whose indices are input positions.

        Inputs that fail the local checks never leave the machine: they are reported
        in ``rejected`` with ``reason="schema_invalid"``. On an error, the raised
        :class:`APIError` or :class:`TransportError` carries ``offset`` (the failed
        chunk's first input position) and ``partial`` (the report so far, already
        committed).
        """
        report: BulkReport = {
            "summary": {"received": 0, "accepted": 0, "rejected": 0},
            "accepted": [],
            "rejected": [],
        }
        start = 0
        # Each input is prepared as it is read, so a producer that reuses and edits one
        # mutable object between yields cannot change an input already taken.
        prepared = (_prepare(value) for value in _inputs.iter_many(values))
        for chunk in _chunks(prepared, self._chunk_size):
            try:
                self._register_chunk(chunk, start, report)
            except (APIError, TransportError) as exc:
                raise _with_progress(exc, start, report) from exc
            start += len(chunk)
        return report

    def _register_chunk(
        self, chunk: list[dict[str, Any] | str], start: int, report: BulkReport
    ) -> None:
        accepted, rejected = [], []
        submitted: list[int] = []
        features: list[dict[str, Any]] = []
        for index, item in enumerate(chunk, start):
            if isinstance(item, str):  # a local rejection's detail
                rejected.append(
                    {
                        "index": index,
                        "reason": "schema_invalid",
                        "detail": item,
                        "external_id": None,
                    }
                )
            else:
                features.append(item)
                submitted.append(index)
        if features:
            response = self._request(
                "POST",
                "/items/bulk",
                payload={"type": "FeatureCollection", "features": features},
            )
            body = self._json("POST", "/items/bulk", response, "accepted", "rejected")
            if not _covers(body, len(features)):
                raise _unexpected("POST", f"{self._base_url}/items/bulk", response)
            accepted = [{**row, "index": submitted[row["index"]]} for row in body["accepted"]]
            rejected += [{**row, "index": submitted[row["index"]]} for row in body["rejected"]]
        report["accepted"].extend(sorted(accepted, key=lambda row: row["index"]))
        report["rejected"].extend(sorted(rejected, key=lambda row: row["index"]))
        summary = report["summary"]
        summary["received"] += len(chunk)
        summary["accepted"] += len(accepted)
        summary["rejected"] += len(rejected)

    # --- transport -----------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: Any = None,
        params: dict[str, str] | None = None,
    ) -> httpx.Response:
        content = None
        headers = None
        if payload is not None:
            content = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
            headers = {"Content-Type": "application/json"}
        url = f"{self._base_url}{path}"
        shown = f"{method} {url}"
        for attempt in range(self._retries + 1):
            is_last = attempt == self._retries
            wait = None
            response: httpx.Response | None = None
            try:
                response = self._http.request(
                    method,
                    url,
                    content=content,
                    headers=headers,
                    params=params,
                    timeout=self._timeout,
                )
            except httpx.HTTPStatusError as exc:  # a caller's hook raised on the status
                target = httpx.URL(url)
                if (exc.request.url.host, exc.request.url.path) != (target.host, target.path):
                    # Raised for another request (e.g. an auth flow's token request).
                    raise TransportError(f"{shown} failed: {exc!r}") from exc
                response = _readable(exc.response)
            except httpx.TransportError as exc:
                if is_last:
                    raise TransportError(f"{shown} failed: {exc!r}") from exc
            except httpx.HTTPError as exc:  # e.g. an undecodable body: not worth retrying
                raise TransportError(f"{shown} failed: {exc!r}") from exc
            if response is not None:
                if response.is_success:
                    return response
                if is_last or response.status_code not in _RETRY_STATUSES:
                    raise _api_error(shown, response)
                wait = _retry_after(response)
            if wait is None:
                backoff = min(_BACKOFF_CAP_S, _BACKOFF_BASE_S * 2**attempt)
                wait = backoff * random.uniform(0.5, 1)  # nosec B311: jitter, not security
            time.sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover

    def _json(self, method: str, path: str, response: httpx.Response, *keys: str) -> Any:
        """The reply's JSON object, which must hold ``keys``; anything else is an APIError."""
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not all(key in body for key in keys):
            raise _unexpected(method, f"{self._base_url}{path}", response)
        return body


def _uuid(value: UUID | str) -> str:
    try:
        return str(value if isinstance(value, UUID) else UUID(str(value)))
    except ValueError as exc:
        raise ValueError(f"not a geoid (UUID): {value!r}") from exc


def _prepare(value: GeometryLike) -> dict[str, Any] | str:
    """The wire feature, or the local rejection's detail (not the exception, whose
    traceback would keep the input alive until the chunk is sent)."""
    try:
        return _inputs.prepare_feature(value)
    except InvalidGeometryError as exc:
        return exc.detail


def _readable(response: httpx.Response) -> httpx.Response:
    """The response with its body read, or an empty copy if the body cannot be read."""
    try:
        response.read()
    except (httpx.HTTPError, httpx.StreamError):
        return httpx.Response(
            response.status_code, headers=response.headers, request=response.request
        )
    return response


def _covers(body: dict[str, Any], submitted: int) -> bool:
    """True when the bulk reply names each submitted position exactly once, every accepted
    row carries a geoid and every rejected row a reason."""
    accepted, rejected = body["accepted"], body["rejected"]
    if not (isinstance(accepted, list) and isinstance(rejected, list)):
        return False
    rows = [*accepted, *rejected]
    if not all(isinstance(row, dict) and type(row.get("index")) is int for row in rows):
        return False
    if not all(isinstance(row.get("geoid"), str) for row in accepted):
        return False
    if not all(isinstance(row.get("reason"), str) for row in rejected):
        return False
    return sorted(row["index"] for row in rows) == list(range(submitted))


def _is_feature(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and value.get("type") == "Feature"
        and isinstance(value.get("id"), str)
        and "geometry" in value
        and (value["geometry"] is None or isinstance(value["geometry"], dict))
    )


def _is_resolve_reply(body: dict[str, Any], requested: list[str]) -> bool:
    """True when the reply splits ``requested`` into found and not found, in request order."""
    features, not_found = body["features"], body["not_found"]
    if body.get("type") != "FeatureCollection":
        return False
    if not (isinstance(features, list) and all(_is_feature(feature) for feature in features)):
        return False
    if not (isinstance(not_found, list) and all(isinstance(g, str) for g in not_found)):
        return False
    found = [feature["id"] for feature in features]
    found_set = set(found)
    return found == [g for g in requested if g in found_set] and not_found == [
        g for g in requested if g not in found_set
    ]


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds to wait from a ``Retry-After`` header (delay or HTTP date), capped."""
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - datetime.now(UTC)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return min(max(seconds, 0.0), _RETRY_AFTER_CAP_S)


def _chunks(items: Iterator[Any], size: int) -> Iterator[list[Any]]:
    while chunk := list(islice(items, size)):
        yield chunk


def _api_error(shown: str, response: httpx.Response) -> APIError:
    try:
        body: Any = response.json()
    except ValueError:
        body = response.text
    return APIError(
        f"{shown} answered {response.status_code}: {body}",
        status=response.status_code,
        body=body,
    )


def _unexpected(method: str, url: str, response: httpx.Response) -> APIError:
    return APIError(
        f"{method} {url} answered {response.status_code} with an unexpected reply:"
        f" {response.text[:200]!r}",
        status=response.status_code,
        body=response.text,
    )


def _with_progress(
    exc: APIError | TransportError, offset: int, partial: Any
) -> APIError | TransportError:
    if isinstance(exc, APIError):
        return type(exc)(str(exc), status=exc.status, body=exc.body, offset=offset, partial=partial)
    return TransportError(str(exc), offset=offset, partial=partial)
