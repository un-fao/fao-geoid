"""Error classes shared by the offline and online APIs."""

from __future__ import annotations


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
