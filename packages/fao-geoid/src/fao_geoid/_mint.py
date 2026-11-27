"""Offline minting: the geoid of a geometry, with no network call."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fao_geoid import _inputs
from fao_geoid._identity import geoid_v2
from fao_geoid._inputs import GeometryLike, ManyGeometries
from fao_geoid._types import InvalidGeometryError


def mint(value: GeometryLike, *, check_valid: bool = False) -> UUID:
    """Compute the geoid of one geometry, Feature, ``__geo_interface__`` object or WKT.

    Raises :class:`InvalidGeometryError` for an input the server would reject on
    structure. ``check_valid=True`` (needs ``fao-geoid[geometry]``) also rejects a
    geometry that is not OGC-valid, as the server's database does.
    """
    geometry, feature_id = _inputs.split_feature(value)
    _inputs.check_feature_id(feature_id)
    if isinstance(geometry, str):
        geometry = _inputs.decode_wkt(geometry)
    normalized = _inputs.normalize_geometry(geometry)
    try:
        geoid = geoid_v2(normalized)
    except ValueError as exc:
        raise InvalidGeometryError(str(exc)) from exc
    if check_valid:
        _inputs.check_valid(normalized)
    return geoid


def mint_many(
    values: ManyGeometries,
    *,
    check_valid: bool = False,
    errors: Literal["raise", "coerce"] = "raise",
) -> list[UUID | None]:
    """Compute the geoids of many inputs, in input order.

    ``values`` is an iterable of inputs, a FeatureCollection mapping, or an object
    whose ``__geo_interface__`` is a FeatureCollection. With ``errors="raise"`` an
    invalid input raises :class:`InvalidGeometryError` carrying its ``index``; with
    ``errors="coerce"`` its position holds ``None``.
    """
    if errors not in ("raise", "coerce"):
        raise ValueError(f"errors must be 'raise' or 'coerce', got {errors!r}")
    geoids: list[UUID | None] = []
    for index, value in enumerate(_inputs.iter_many(values)):
        try:
            geoids.append(mint(value, check_valid=check_valid))
        except InvalidGeometryError as exc:
            if errors == "raise":
                raise InvalidGeometryError(exc.detail, index=index) from exc
            geoids.append(None)
    return geoids
