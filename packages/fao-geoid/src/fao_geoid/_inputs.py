"""Turn user inputs into validated GeoJSON geometries, in one pure-Python pass.

The checks mirror what the GeoID server accepts for a feature's geometry and id
(structure, latitude range, 2D-only, lattice limits), so a row that passes here is
not rejected by the server's schema. Topology (``check_valid``) needs shapely.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Any, Protocol, TypeAlias

from fao_geoid._identity import canonical_bytes
from fao_geoid._types import InvalidGeometryError


class SupportsGeoInterface(Protocol):
    @property
    def __geo_interface__(self) -> Mapping[str, Any]: ...


GeometryLike: TypeAlias = Mapping[str, Any] | SupportsGeoInterface | str
ManyGeometries: TypeAlias = Iterable[GeometryLike] | Mapping[str, Any] | SupportsGeoInterface

TWO_D_ONLY_MESSAGE = (
    "3D (Z) coordinates are not supported: GeoID is 2D-only "
    "(strip the altitude/elevation ordinate and resubmit)"
)
MEASURED_MESSAGE = (
    "measured (M) coordinates are not supported: GeoID is 2D-only "
    "(resubmit the XY coordinates only)"
)


def split_feature(value: GeometryLike) -> tuple[Mapping[str, Any] | str, object]:
    """Return ``(geometry, raw feature id)``; the geometry is a mapping or WKT text."""
    if isinstance(value, str):
        return value, None
    try:
        geo_interface = getattr(value, "__geo_interface__", None)
    except Exception as exc:  # third-party objects: any failure is an invalid input
        raise InvalidGeometryError(f"__geo_interface__ failed: {exc!r}") from exc
    if geo_interface is not None:
        value = geo_interface
    if not isinstance(value, Mapping):
        raise InvalidGeometryError(
            "expected a GeoJSON geometry or Feature, an object with __geo_interface__, "
            f"or a WKT string; got {type(value).__name__}"
        )
    kind = value.get("type")
    if kind == "FeatureCollection":
        raise InvalidGeometryError("a FeatureCollection holds many inputs: use the _many function")
    if kind != "Feature":
        return value, None
    geometry = value.get("geometry")
    if geometry is None:
        raise InvalidGeometryError("geometry is required")
    if not isinstance(geometry, (Mapping, str)):
        raise InvalidGeometryError("a Feature's geometry must be a GeoJSON object or a WKT string")
    return geometry, value.get("id")


def check_feature_id(raw: object) -> str | int | None:
    """A Feature id is a string or a non-bool integer; ``None`` means absent."""
    if raw is None or isinstance(raw, str):
        return raw
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    raise InvalidGeometryError(f"feature id must be a string or an integer, got {raw!r}")


def _position(value: object) -> list[float]:
    if not isinstance(value, (list, tuple)):
        raise InvalidGeometryError(f"position must be a [lon, lat] pair, got {value!r}")
    if len(value) > 2:
        raise InvalidGeometryError(TWO_D_ONLY_MESSAGE)
    if len(value) != 2:
        raise InvalidGeometryError(f"position must be a [lon, lat] pair, got {value!r}")
    try:
        lon, lat = float(value[0]), float(value[1])
    except (TypeError, ValueError, OverflowError) as exc:
        raise InvalidGeometryError(f"coordinates must be numbers, got {value!r}") from exc
    if not (math.isfinite(lon) and math.isfinite(lat)):
        raise InvalidGeometryError(f"coordinates must be finite numbers, got lon={lon}, lat={lat}")
    # The server bounds latitude by the CRS area of use (PostGIS postgis_srs) and
    # mirrors EPSG:4326's [-90, 90] in its schema; with no PostGIS here, the same
    # value is written out. Longitude is cyclic and has no range check (ADR-012).
    if not -90.0 <= lat <= 90.0:
        raise InvalidGeometryError(
            f"latitude out of range: lat={lat}, expected [-90.0, 90.0] "
            "(EPSG:4326 area of use); GeoJSON is lon,lat — check for a swapped pair"
        )
    # The identity lattice stores round(lon * 1e7) as int64; compare the scaled float
    # (never round() it, which raises OverflowError on inf).
    if not abs(lon * 1e7) < 2.0**63:
        raise InvalidGeometryError(
            "coordinate too large for the identity lattice: |coordinate| x 1e7 must fit a "
            f"signed 64-bit integer (about 9.2e11 degrees): lon={lon}"
        )
    return [lon, lat]


def _sequence(value: object, what: str) -> list | tuple:
    if not isinstance(value, (list, tuple)):
        raise InvalidGeometryError(f"{what} must be a list, got {value!r}")
    return value


def _ring(value: object) -> list[list[float]]:
    ring = [_position(p) for p in _sequence(value, "a polygon ring")]
    if len(ring) < 4:
        raise InvalidGeometryError("a polygon ring needs at least 4 positions")
    if ring[0] != ring[-1]:
        raise InvalidGeometryError("a polygon ring must be closed (first position == last)")
    return ring


def _polygon(value: object) -> list[list[list[float]]]:
    # A polygon with no rings passes here; the recipe rejects it (as the server does).
    return [_ring(r) for r in _sequence(value, "a polygon")]


def _line(value: object) -> list[list[float]]:
    line = [_position(p) for p in _sequence(value, "a line")]
    if len(line) < 2:
        raise InvalidGeometryError("a line needs at least 2 positions")
    return line


_PARSERS = {
    "MultiPoint": lambda c: [_position(p) for p in c],
    "Polygon": _polygon,
    "MultiPolygon": lambda c: [_polygon(p) for p in c],
    "LineString": _line,
    "MultiLineString": lambda c: [_line(p) for p in c],
}


def normalize_geometry(geometry: Mapping[str, Any]) -> dict[str, Any]:
    """Validate structure, 2D-ness and coordinates; return ``{type, coordinates}`` as floats."""
    kind = geometry.get("type")
    coordinates = geometry.get("coordinates")
    if kind == "Point":
        return {"type": kind, "coordinates": _position(coordinates)}
    parse = _PARSERS.get(kind) if isinstance(kind, str) else None
    if parse is None:
        raise InvalidGeometryError(
            f"unsupported geometry type {kind!r}: expected Point, MultiPoint, "
            "LineString, MultiLineString, Polygon or MultiPolygon"
        )
    if not _sequence(coordinates, "coordinates"):
        raise InvalidGeometryError("geometry is empty: it carries no coordinates")
    return {"type": kind, "coordinates": parse(coordinates)}


def check_identity(geometry: dict[str, Any]) -> None:
    """Reject a geometry the recipe cannot canonicalize (lattice degeneracy and the like)."""
    try:
        canonical_bytes(geometry)
    except ValueError as exc:
        raise InvalidGeometryError(str(exc)) from exc


def prepare_feature(value: GeometryLike, *, external_id: str | None = None) -> dict[str, Any]:
    """The wire Feature for one input: WKT text verbatim, else the normalized geometry.

    Only ``type``, ``geometry`` and ``id`` are sent; ``external_id`` overrides the
    Feature's own id. WKT is validated by the server, so no WKT parser is needed.
    """
    geometry, raw_id = split_feature(value)
    feature_id = check_feature_id(raw_id if external_id is None else external_id)
    if not isinstance(geometry, str):
        geometry = normalize_geometry(geometry)
        check_identity(geometry)
    feature: dict[str, Any] = {"type": "Feature", "geometry": geometry}
    if feature_id is not None:
        feature["id"] = feature_id
    return feature


def _shapely() -> Any:
    try:
        import shapely
        import shapely.geometry
    except ImportError as exc:
        raise ImportError(
            "WKT input and check_valid=True need shapely: pip install 'fao-geoid[geometry]'"
        ) from exc
    return shapely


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
    NUL. It can also infer XY for a point whose third ordinate is NaN, so a Z or M
    dimension vanishes: before 3.12 for every type, and in 3.13 still for a MULTIPOINT
    without inner parentheses. Before 3.12 it ignores text after the first geometry.
    Checking the text needs none of GEOS's or shapely's version-dependent behaviour.
    EMPTY is rejected outright: no empty geometry is accepted, and shapely 2.1 cannot
    map a MULTIPOINT with an empty member.
    """
    if not raw.isascii():
        raise InvalidGeometryError("invalid WKT geometry: the text must be ASCII")
    if _WKT_CONTROL.search(raw):
        raise InvalidGeometryError("invalid WKT geometry: the text contains a control character")
    head, has_body, rest = raw.partition("(")
    words = head.upper().split()
    kind = words[0] if words else ""
    if kind == "GEOMETRYCOLLECTION":
        raise InvalidGeometryError("unsupported geometry type: GeometryCollection")
    if kind not in _WKT_TYPES:
        raise InvalidGeometryError(f"invalid WKT geometry: unknown geometry type {kind or head!r}")
    modifiers = [word for word in words[1:] if word != "EMPTY"]
    if modifiers == ["M"]:
        raise InvalidGeometryError(MEASURED_MESSAGE)
    if modifiers in (["Z"], ["ZM"]):
        raise InvalidGeometryError(TWO_D_ONLY_MESSAGE)
    if "EMPTY" in words[1:]:
        raise InvalidGeometryError("invalid WKT geometry: the geometry is empty")
    if modifiers or not has_body:
        raise InvalidGeometryError(f"invalid WKT geometry: unexpected {head.strip()!r}")
    depth = 1  # the "(" that partition consumed
    for paren in _WKT_PARENS.finditer(rest):
        depth += 1 if paren.group() == "(" else -1
        if depth == 0:
            if rest[paren.end() :].strip():
                raise InvalidGeometryError(
                    "invalid WKT geometry: unexpected text after the geometry"
                )
            break
    if depth:
        raise InvalidGeometryError("invalid WKT geometry: unbalanced parentheses")
    for chunk in _WKT_CHUNKS.finditer(rest):
        text = chunk.group().strip()
        ordinates = text.split()
        if not ordinates:
            continue
        if text.upper() == "EMPTY":
            raise InvalidGeometryError("invalid WKT geometry: a multi-geometry has an empty member")
        if len(ordinates) not in (2, 3, 4):
            raise InvalidGeometryError(f"invalid WKT geometry: expected 'x y', got {text!r}")
        # Decimal numbers only: on this ASCII, whitespace-split text, float() reads exactly
        # that apart from "_" digit separators. NaN and infinity convert, so a non-finite
        # third ordinate is still reported as a dimension.
        if "_" in text:
            raise InvalidGeometryError(f"invalid WKT geometry: non-numeric coordinate {text!r}")
        try:
            values = [float(value) for value in ordinates]
        except ValueError:
            raise InvalidGeometryError(
                f"invalid WKT geometry: non-numeric coordinate {text!r}"
            ) from None
        if len(values) != 2:
            raise InvalidGeometryError(TWO_D_ONLY_MESSAGE)
        if not all(math.isfinite(value) for value in values):
            raise InvalidGeometryError("invalid WKT geometry: coordinates must be finite numbers")


def decode_wkt(text: str) -> dict[str, Any]:
    """Decode WKT to a GeoJSON geometry, rejecting what the server's decoder rejects."""
    _check_wkt_text(text)
    shapely = _shapely()
    try:
        geometry = shapely.from_wkt(text)
    except (shapely.errors.GEOSException, NotImplementedError) as exc:
        raise InvalidGeometryError(f"invalid WKT geometry: {exc}") from exc
    return shapely.geometry.mapping(geometry)


def check_valid(geometry: dict[str, Any]) -> None:
    """OGC isValid on the geometry as given, with no repair (mirrors ``ST_IsValid``)."""
    shapely = _shapely()
    shape = shapely.geometry.shape(geometry)
    if not shape.is_valid:
        raise InvalidGeometryError(f"geometry is not valid: {shapely.is_valid_reason(shape)}")


def iter_many(values: ManyGeometries) -> Iterator[GeometryLike]:
    """Iterate a ``_many`` input: an iterable, or a FeatureCollection in any form."""
    geo_interface = getattr(values, "__geo_interface__", None)
    container = geo_interface if geo_interface is not None else values
    if isinstance(container, Mapping):
        if container.get("type") != "FeatureCollection":
            raise TypeError(
                "expected an iterable of inputs or a FeatureCollection; "
                "for a single input use the function without _many"
            )
        features = container.get("features")
        if not isinstance(features, (list, tuple)):
            raise TypeError("the FeatureCollection has no features list")
        return iter(features)
    if isinstance(values, str):
        raise TypeError("expected an iterable of inputs, got str")
    try:
        return iter(values)
    except TypeError:
        raise TypeError(f"expected an iterable of inputs, got {type(values).__name__}") from None
