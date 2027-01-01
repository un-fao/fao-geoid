"""Error classes and response shapes shared by the offline and online APIs."""

from __future__ import annotations

from typing import Any, TypeAlias, TypedDict


class GeoIDError(Exception):
    """Base class for this package's own errors.

    Misuse (a wrong argument type or value) raises ``TypeError`` or ``ValueError``, and a
    missing extra raises ``ImportError``.
    """


class InvalidGeometryError(GeoIDError, ValueError):
    """An input failed a local check before minting or registering.

    ``index`` is the input position in a ``_many`` call and ``None`` otherwise;
    ``detail`` is the message without the position prefix.
    """

    def __init__(self, detail: str, *, index: int | None = None) -> None:
        super().__init__(detail if index is None else f"input {index}: {detail}")
        self.detail = detail
        self.index = index


class APIError(GeoIDError):
    """The API answered with an error status, or with a success reply the client cannot use.

    In a ``_many`` call, ``offset`` is the input position of the failed chunk's
    first item and ``partial`` the merged result of the chunks before it, which
    the server has already committed.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int,
        body: Any,
        offset: int | None = None,
        partial: Any = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.body = body
        self.offset = offset
        self.partial = partial


class NotFoundError(APIError):
    """The geoid resolves to nothing (404)."""


class TransportError(GeoIDError):
    """The request failed on the network (connection, timeout).

    After a timeout the outcome of a write is unknown; resubmitting is safe,
    because registering the same geometry again returns the same geoid.
    ``offset`` and ``partial`` are set as for :class:`APIError`.
    """

    def __init__(self, message: str, *, offset: int | None = None, partial: Any = None) -> None:
        super().__init__(message)
        self.offset = offset
        self.partial = partial


# --- Response shapes: the JSON the API returns, unchanged (``geoid`` stays a str) ---

Feature: TypeAlias = dict[str, Any]


class MintResponse(TypedDict):
    geoid: str
    uri: str
    external_id: str | None


class BulkAccepted(TypedDict):
    index: int
    geoid: str
    uri: str
    external_id: str | None


class BulkRejected(TypedDict):
    index: int
    reason: str
    detail: str | None
    external_id: str | None


class BulkSummary(TypedDict):
    received: int
    accepted: int
    rejected: int


class BulkReport(TypedDict):
    summary: BulkSummary
    accepted: list[BulkAccepted]
    rejected: list[BulkRejected]


class ResolveResponse(TypedDict):
    type: str
    features: list[Feature]
    not_found: list[str]
