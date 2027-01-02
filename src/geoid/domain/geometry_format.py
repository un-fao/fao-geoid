"""Geometry serialization formats — the single home for all format knowledge.

GeoID moves geometry around as one canonical representation: the **GeoJSON
geometry dict** (``{"type": ..., "coordinates": ...}``). The database is the only
GeoJSON gateway (``ST_GeomFromGeoJSON`` in, ``ST_AsGeoJSON`` out) and the dedup
hash recipe is computed entirely from that — so every supported wire format is
defined purely as a *codec* that converts to/from that one dict, and nothing
outside this module needs to know a second format exists.

Adding a third format = add one ``GeometryCodec`` + one registry entry. Changing a
format's internals = edit one codec. The outer layers only ever call
``decode_geometry`` / ``encode_geometry`` / ``negotiate_format``.

WKT is a documented *vendor extension* on the OGC read surface (GeoJSON stays the
default and the only encoding in ``/conformance``). Plain WKT only — assumed
EPSG:4326, never reprojected, matching the no-transform contract; EWKT is rejected.
"""

from __future__ import annotations

import math
import re
from enum import StrEnum
from typing import Protocol

from shapely import from_wkt
from shapely.errors import GEOSException
from shapely.geometry import mapping, shape


class GeometryFormat(StrEnum):
    GEOJSON = "geojson"
    WKT = "wkt"


GEOJSON_MEDIA_TYPE = "application/geo+json"

TWO_D_ONLY_MESSAGE = (
    "3D (Z) coordinates are not supported: GeoID is 2D-only "
    "(strip the altitude/elevation ordinate and resubmit)"
)
MEASURED_MESSAGE = (
    "measured (M) coordinates are not supported: GeoID is 2D-only "
    "(resubmit the XY coordinates only)"
)
WKT_MEDIA_TYPE = "text/plain"

# The linear OGC types GEOS can map to GeoJSON. Curved types, and GeometryCollection
# (handled separately), are rejected by name before GEOS sees the text.
_WKT_TYPES = frozenset(
    {"POINT", "LINESTRING", "POLYGON", "MULTIPOINT", "MULTILINESTRING", "MULTIPOLYGON"}
)
_WKT_CHUNKS = re.compile(r"[^(),]+")
_WKT_PARENS = re.compile(r"[()]")
# Python treats these as whitespace (or GEOS stops at them); GEOS's tokenizer does not.
_WKT_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _check_wkt_text(raw: str) -> None:
    """Reject WKT that GEOS would silently misread, from the text alone.

    GEOS matches type names by prefix (``POINTS`` reads as ``POINT``) and stops at a
    NUL. Before 3.12 it also infers XY for a point whose third ordinate is NaN (so a
    Z or M dimension can vanish) and ignores text after the first geometry. Checking
    the text needs none of GEOS's or shapely's version-dependent behaviour. EMPTY
    is rejected outright: no empty geometry is accepted, and older shapely cannot
    map one.
    """
    if not raw.isascii():
        raise ValueError("invalid WKT geometry: the text must be ASCII")
    if _WKT_CONTROL.search(raw):
        raise ValueError("invalid WKT geometry: the text contains a control character")
    head, has_body, rest = raw.partition("(")
    words = head.upper().split()
    kind = words[0] if words else ""
    if kind == "GEOMETRYCOLLECTION":
        raise ValueError("unsupported geometry type: GeometryCollection")
    if kind not in _WKT_TYPES:
        raise ValueError(f"invalid WKT geometry: unknown geometry type {kind or head!r}")
    modifiers = [word for word in words[1:] if word != "EMPTY"]
    if modifiers == ["M"]:
        raise ValueError(MEASURED_MESSAGE)
    if modifiers in (["Z"], ["ZM"]):
        raise ValueError(TWO_D_ONLY_MESSAGE)
    if "EMPTY" in words[1:]:
        raise ValueError("invalid WKT geometry: the geometry is empty")
    if modifiers or not has_body:
        raise ValueError(f"invalid WKT geometry: unexpected {head.strip()!r}")
    depth = 1  # the "(" that partition consumed
    for paren in _WKT_PARENS.finditer(rest):
        depth += 1 if paren.group() == "(" else -1
        if depth == 0:
            if rest[paren.end() :].strip():
                raise ValueError("invalid WKT geometry: unexpected text after the geometry")
            break
    if depth:
        raise ValueError("invalid WKT geometry: unbalanced parentheses")
    for chunk in _WKT_CHUNKS.finditer(rest):
        text = chunk.group().strip()
        ordinates = text.split()
        if not ordinates:
            continue
        if text.upper() == "EMPTY":
            raise ValueError("invalid WKT geometry: a multi-geometry has an empty member")
        if len(ordinates) not in (2, 3, 4):
            raise ValueError(f"invalid WKT geometry: expected 'x y', got {text!r}")
        # Decimal numbers only: on this ASCII, whitespace-split text, float() reads exactly
        # that apart from "_" digit separators. NaN and infinity convert, so a non-finite
        # third ordinate is still reported as a dimension.
        if "_" in text:
            raise ValueError(f"invalid WKT geometry: non-numeric coordinate {text!r}")
        try:
            values = [float(value) for value in ordinates]
        except ValueError:
            raise ValueError(f"invalid WKT geometry: non-numeric coordinate {text!r}") from None
        if len(values) != 2:
            raise ValueError(TWO_D_ONLY_MESSAGE)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("invalid WKT geometry: coordinates must be finite numbers")


class GeometryCodec(Protocol):
    """A bidirectional converter between a wire format and the canonical dict."""

    def decode(self, raw: dict | str) -> dict:
        """Parse the wire form into a canonical GeoJSON geometry dict."""
        ...

    def encode(self, geojson_geometry: dict) -> str | dict:
        """Render a canonical GeoJSON geometry dict into the wire form."""
        ...


class GeoJsonCodec:
    """Identity codec — GeoJSON *is* the canonical representation."""

    def decode(self, raw: dict | str) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("GeoJSON geometry must be an object")
        return raw

    def encode(self, geojson_geometry: dict) -> dict:
        return geojson_geometry


class WktCodec:
    """Well-Known Text codec, pivoting on shapely.

    ``decode`` checks the text first (``_check_wkt_text``): unknown or curved type
    names, a GeometryCollection, any Z or M dimension, EMPTY members (``mapping()``
    cannot convert them), non-finite coordinates and NUL characters are rejected
    before GEOS parses, so its lenient reader cannot change what was submitted.
    Every rejection is a ``ValueError``, so it answers 422 on a single POST and
    ``schema_invalid`` on a bulk row.
    Every type that decodes (points, lines, polygons and their multi forms) is one
    the schema accepts.
    """

    def decode(self, raw: dict | str) -> dict:
        if not isinstance(raw, str):
            raise ValueError("WKT geometry must be a string")
        _check_wkt_text(raw)
        try:
            geometry = from_wkt(raw)
        except (GEOSException, NotImplementedError) as exc:
            raise ValueError(f"invalid WKT geometry: {exc}") from exc
        return mapping(geometry)

    def encode(self, geojson_geometry: dict) -> str:
        try:
            return shape(geojson_geometry).wkt
        except (GEOSException, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"cannot encode geometry as WKT: {exc}") from exc


_REGISTRY: dict[GeometryFormat, GeometryCodec] = {
    GeometryFormat.GEOJSON: GeoJsonCodec(),
    GeometryFormat.WKT: WktCodec(),
}


def decode_geometry(raw: dict | str) -> dict:
    """Decode an incoming geometry to the canonical GeoJSON geometry dict.

    A GeoJSON object routes to the (identity) GeoJSON codec; a string routes to the
    WKT codec; anything else is a contract error. A malformed value raises
    ``ValueError`` which the schema layer surfaces as 422.
    """
    if isinstance(raw, dict):
        return _REGISTRY[GeometryFormat.GEOJSON].decode(raw)
    if isinstance(raw, str):
        return _REGISTRY[GeometryFormat.WKT].decode(raw)
    raise ValueError(f"geometry must be a GeoJSON object or a WKT string, got {type(raw).__name__}")


def encode_geometry(geojson_geometry: dict, fmt: GeometryFormat) -> str | dict:
    """Encode a canonical GeoJSON geometry dict into the requested format."""
    return _REGISTRY[fmt].encode(geojson_geometry)


_QUOTED = re.compile(r'"(?:\\.|[^"\\])*("?)')
_TOKEN = r"[!#$%&'*+.^_`|~0-9a-z-]+"
_MEDIA_RANGE = re.compile(f"{_TOKEN}/{_TOKEN}")
_PARAMETER = re.compile(f'{_TOKEN}=({_TOKEN}|"")')
_WEIGHT = re.compile(r"q=(0(\.[0-9]{0,3})?|1(\.0{0,3})?)")


def _ranks_json_first(accept: str) -> bool:
    """Whether a lower-cased ``Accept`` refuses ``text/plain`` or prefers a JSON type to it.

    The higher weight wins, then the earlier entry. A malformed entry settles nothing.
    """
    json_rank = text_rank = not_named = (-1.0, 0)
    # The closing quote is optional to keep the match linear; without it, a lone quote stays
    # and makes the entry malformed.
    unquoted = _QUOTED.sub(lambda match: '"' + match[1], accept)
    for position, entry in enumerate(unquoted.split(",")):
        if not entry.strip(" \t"):
            continue
        media_type, *params = (part.strip(" \t") for part in entry.split(";"))
        params = [p for p in params if p]
        weights = [p for p in params if p.startswith("q=")] or ["q=1"]
        if (
            not _MEDIA_RANGE.fullmatch(media_type)
            or not all(_PARAMETER.fullmatch(p) for p in params)
            or len(weights) > 1
            or not _WEIGHT.fullmatch(weights[0])
        ):
            return False
        rank = (float(weights[0][2:]), -position)
        if media_type in ("application/json", GEOJSON_MEDIA_TYPE):
            json_rank = max(json_rank, rank)
        elif media_type == WKT_MEDIA_TYPE:
            text_rank = max(text_rank, rank)
    return text_rank[0] == 0 or json_rank > text_rank > not_named


def negotiate_format(f_param: str | None, accept_header: str | None) -> GeometryFormat:
    """Resolve the output format OGC-style: ``?f=`` wins, else ``Accept``, else GeoJSON.

    An explicit ``?f=`` overrides the ``Accept`` header (OGC API – Common §8.7);
    an unknown ``?f=`` value raises ``ValueError`` (the router maps it to 400,
    matching the project's closed-contract handling of bad query params). With no
    ``f``, a ``text/plain`` substring in ``Accept`` selects WKT unless the header ranks
    JSON first (``_ranks_json_first``); otherwise GeoJSON, the default encoding.
    """
    if f_param is not None:
        try:
            return GeometryFormat(f_param.lower())
        except ValueError as exc:
            supported = ", ".join(fmt.value for fmt in GeometryFormat)
            raise ValueError(f"unknown format '{f_param}'; supported: {supported}") from exc
    accept = (accept_header or "").lower()
    if WKT_MEDIA_TYPE in accept and not _ranks_json_first(accept):
        return GeometryFormat.WKT
    return GeometryFormat.GEOJSON
