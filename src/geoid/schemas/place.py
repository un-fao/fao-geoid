"""Place schemas — the create request (a GeoJSON Feature) and the mint response."""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated, Any, Literal

from geojson_pydantic import Feature
from geojson_pydantic.geometries import (
    LineString,
    MultiLineString,
    MultiPoint,
    MultiPolygon,
    Point,
    Polygon,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapValidator,
    model_validator,
)

from geoid.domain.geometry_format import TWO_D_ONLY_MESSAGE, decode_geometry
from geoid.domain.geometry_identity import canonical_bytes
from geoid.domain.identifiers import derive_identifiers
from geoid.schemas.ogc import FeatureModel

_GEOMETRY_MODELS = {
    "Point": Point,
    "MultiPoint": MultiPoint,
    "LineString": LineString,
    "MultiLineString": MultiLineString,
    "Polygon": Polygon,
    "MultiPolygon": MultiPolygon,
}


def _validate_named_type_first(geometry: Any, validate_union: ValidatorFunctionWrapHandler) -> Any:
    """Validate a geometry as the type it names, and as the whole union only if that fails.

    The union checks the coordinates against all six types, although only the named one
    can match. A rejected geometry still goes through it, so the error body is the union's.
    """
    name = geometry.get("type") if isinstance(geometry, dict) else None
    model = _GEOMETRY_MODELS.get(name) if isinstance(name, str) else None
    if model is not None:
        try:
            return model.model_validate(geometry)
        except ValidationError:
            pass
    return validate_union(geometry)


# Accepted geometry types. GeometryCollection is NOT accepted and is rejected at the
# schema boundary (422).
SupportedGeometry = Annotated[
    Point | MultiPoint | LineString | MultiLineString | Polygon | MultiPolygon,
    WrapValidator(_validate_named_type_first),
]

# Coordinate rule (ADR-012). The authority is the database CHECK
# ck_place_geom_lat_in_crs_area, which bounds latitude by the CRS area of use read
# from the EPSG/PROJ database (postgis_srs). These two constants mirror EPSG:4326's
# [-90, 90] as a fast-fail pre-check, the same layering as the type, empty and
# lattice-degeneracy checks. Longitude is cyclic (OGC API Features §7.13.2), so it
# has no range check: a vertex at 180.0000000000001 or -180.000005437 is accepted.
_LAT_MIN, _LAT_MAX = -90.0, 90.0

# The identity recipe stores lattice indices round(c * 1e7) as int64. This is a
# representability limit of the frozen recipe (ADR-004/007/011), not a geographic
# rule; past it the recipe raises struct.error and the SQL twin raises 22003.
_LATTICE_LIMIT = 2.0**63
LATTICE_OVERFLOW_MESSAGE = (
    "coordinate too large for the identity lattice: |coordinate| x 1e7 must fit a signed "
    "64-bit integer (about 9.2e11 degrees)"
)


def iter_positions(coordinates: Any) -> Iterator[tuple[float, float]]:
    """Yield every (lon, lat) position in an arbitrarily nested coordinate array.

    Works across Point ([lon,lat]), MultiPoint and LineString (list[position]),
    MultiLineString and Polygon (list[list[position]]) and MultiPolygon
    (list[polygon]) nesting; a leaf position is a sequence whose first element is a
    number.
    """
    if isinstance(coordinates, (list, tuple)) and coordinates:
        head = coordinates[0]
        if isinstance(head, (int, float)):
            yield (float(coordinates[0]), float(coordinates[1]))
            return
        for item in coordinates:
            yield from iter_positions(item)


def _check_position(lon: float, lat: float) -> None:
    """Reject a position the registry cannot accept (ADR-012); longitude is unbounded."""
    if not (math.isfinite(lon) and math.isfinite(lat)):
        raise ValueError(f"coordinates must be finite numbers, got lon={lon}, lat={lat}")
    if not (_LAT_MIN <= lat <= _LAT_MAX):
        raise ValueError(
            f"latitude out of range: lat={lat}, expected [{_LAT_MIN}, {_LAT_MAX}] "
            "(EPSG:4326 area of use); GeoJSON is lon,lat — check for a swapped pair"
        )
    # Latitude is already within ±90, so only longitude can overflow. Compare the scaled
    # float, never round() it: 1e305 * 1e7 is inf, and round(inf) raises OverflowError,
    # which pydantic does not turn into a 422.
    if not abs(lon * 1e7) < _LATTICE_LIMIT:
        raise ValueError(f"{LATTICE_OVERFLOW_MESSAGE}: lon={lon}")


# Swagger "Try it out" bodies. Coordinates are obviously-dummy sequential-digit runs
# at the 7-decimal identity precision (1e-7° lattice) — executable, never a real place.
# The single and bulk polygons are DISTINCT so first-click single-then-bulk mint two
# geoids rather than converging on one (a repeat of either returns the same geoid).
_EXAMPLE_FEATURE = {
    "type": "Feature",
    "id": "my-plot-001",
    "geometry": {
        "type": "Polygon",
        "coordinates": [
            [
                [12.3456789, 45.6789012],
                [12.456789, 45.6789012],
                [12.456789, 45.7890123],
                [12.3456789, 45.7890123],
                [12.3456789, 45.6789012],
            ]
        ],
    },
}


class PlaceCreate(Feature[SupportedGeometry, dict[str, Any] | None]):
    """Incoming GeoJSON Feature for a place.

    The optional GeoJSON ``id`` member becomes the place's ``external_id``
    (collection-scoped unique). Geometry must be a Point/MultiPoint/LineString/
    MultiLineString/Polygon/MultiPolygon in EPSG:4326 (GeometryCollection is
    rejected). A line and its reverse are the same geometry and share one geoid;
    resolving it returns the vertex order that was submitted first. The geometry is
    supplied either as a GeoJSON geometry object **or** as a WKT string (a vendor
    extension; both single create and per-feature bulk). ``properties``
    is optional (a deliberate RFC 7946 input leniency); when provided it is
    accepted but never persisted — provenance records only
    schema/created_by/originating_instance.
    """

    model_config = ConfigDict(json_schema_extra={"example": _EXAMPLE_FEATURE})

    properties: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Supported per RFC 7946 but never persisted — always omitted if provided "
            "(provenance records only schema/created_by/originating_instance)."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _decode_string_geometry(cls, data: Any) -> Any:
        """Accept a WKT-string ``geometry`` member by decoding it to GeoJSON first.

        Runs BEFORE geojson-pydantic parses, so a WKT polygon converges on the exact
        same geometry dict a GeoJSON polygon would — identical geometry text →
        identical ``geoid_geom_hash_default`` → same geoid / 201. A GeoJSON object
        ``geometry`` is left untouched (the default path is byte-for-byte unchanged);
        a malformed WKT string raises ``ValueError`` → ``ValidationError`` → 422.
        """
        if isinstance(data, dict) and isinstance(data.get("geometry"), str):
            return {**data, "geometry": decode_geometry(data["geometry"])}
        return data

    @model_validator(mode="after")
    def _validate_geometry(self) -> PlaceCreate:
        if self.geometry is None:
            raise ValueError("geometry is required")
        if self.geometry.has_z:
            raise ValueError(TWO_D_ONLY_MESSAGE)
        for lon, lat in iter_positions(self.geometry.coordinates):
            _check_position(lon, lat)
        # The geometry must have a v2 identity (recipe v2, ADR-007): an empty geometry
        # (e.g. MultiPoint [], which geojson-pydantic accepts), a ring that collapses
        # below 3 distinct 1e-7-lattice vertices (or to zero lattice area), a line that
        # collapses below 2, or a MultiPolygon member without rings, raises ValueError
        # here → a clear 422 (uniform for GeoJSON + WKT, single + bulk) rather than the
        # DB backstop (GD001). Same rationale as the Z rejection above (ADR-006): an
        # identity service must not silently merge or vanish distinct submissions.
        canonical_bytes({"type": self.geometry.type, "coordinates": self.geometry.coordinates})
        return self

    @property
    def external_id(self) -> str | None:
        return None if self.id is None else str(self.id)


def geometry_to_geojson(feature: PlaceCreate) -> str:
    """Serialise a feature's geometry to a GeoJSON geometry string for PostGIS.

    The SINGLE source for both the single-row and the bulk write paths (both reach
    ``place_repo.insert_place`` through ``registry_service``), so they stage
    byte-identical geometry text into ``ST_GeomFromGeoJSON`` — a divergence here
    would break the golden-vector hash parity the two paths share.
    """
    geom = feature.geometry
    return json.dumps({"type": geom.type, "coordinates": geom.coordinates})


class MintResponse(BaseModel):
    """Response to a successful POST (201): the resolvable forms of the geoid.

    The mint is idempotent: a geometry already registered answers with the same
    status and body shape as a first mint, carrying its existing geoid. The body
    reports the geoid, never where the row lives.
    """

    geoid: str = Field(
        description="The geoid — a content-addressed UUIDv8 derived from the geometry; "
        "the canonical, immutable identifier."
    )
    uri: str = Field(description="Durable resolver URI, e.g. https://data.fao.org/geoid/<uuid>.")
    external_id: str | None = Field(default=None)


class PlaceRecord(BaseModel):
    """A geometry-free place record — one row of a listing.

    Backs both ``GET /me/geoids`` (the caller's own mints) and the sysadmin
    ``GET /manage/collections/{id}/items`` inventory. Deliberately carries NO
    geometry: listings answer "which geoids", never "which shapes" — resolve a
    geoid for the feature itself.
    """

    geoid: str
    uri: str
    collection: str
    external_id: str | None = None
    created_at: datetime

    @classmethod
    def from_row(cls, row: dict[str, Any], *, base_url: str) -> PlaceRecord:
        ids = derive_identifiers(row["geoid"], base_url=base_url)
        return cls(
            geoid=ids["geoid"],
            uri=ids["uri"],
            collection=row["collection_slug"],
            external_id=row.get("external_id"),
            created_at=row["created_at"],
        )


# --- Bulk write (synchronous multi-geometry POST) ---------------------------

# Per-feature reject discriminator. Maps 1:1 to the single-row write path's status
# for the same failure: the 4xx classes below read exactly like the response a
# single POST would return, and internal_error mirrors the single-row 500 (an
# unrecognised integrity violation answers 500 there, one rejected row here).
# time_limit has no single-row counterpart.
BulkRejectReason = Literal[
    "schema_invalid",  # failed the PlaceCreate schema, or external_id too long (single-row 422)
    "invalid_geometry",  # unsupported type / not ST_IsValid / unparseable GeoJSON (422)
    "external_id_conflict",  # duplicate (collection, external_id) — 409
    "geoid_conflict",  # geoid PK collision — 409 (backstop)
    "internal_error",  # unrecognised integrity constraint — logged, surfaced honestly
    "time_limit",  # not processed: the request had used up GEOID_BULK_TIME_LIMIT_MS
]


_EXAMPLE_FEATURE_COLLECTION = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "id": "my-point-001",
            "geometry": {"type": "Point", "coordinates": [12.3456789, 56.7890123]},
        },
        {
            "type": "Feature",
            "id": "my-plot-002",
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [23.456789, 6.7890123],
                        [23.5678901, 6.7890123],
                        [23.5678901, 6.8901234],
                        [23.456789, 6.8901234],
                        [23.456789, 6.7890123],
                    ]
                ],
            },
        },
    ],
}


class BulkFeatureCollection(BaseModel):
    """A GeoJSON FeatureCollection (RFC 7946 §3.3) submitted to the bulk route.

    Each feature is validated individually, so one malformed feature is rejected on
    its own rather than failing the whole request. An empty ``features`` list or a
    wrong ``type`` is rejected up front with 422.
    """

    model_config = ConfigDict(json_schema_extra={"example": _EXAMPLE_FEATURE_COLLECTION})

    type: Literal["FeatureCollection"]
    features: list[dict[str, Any]] = Field(min_length=1)


class BulkAccepted(BaseModel):
    """A feature that minted a new geoid or matched an existing one (mirrors
    :class:`MintResponse`)."""

    index: int = Field(description="Zero-based position in the submitted features array.")
    geoid: str
    uri: str
    external_id: str | None = None


class BulkRejected(BaseModel):
    """A feature that did not mint, with the reason it was skipped.

    Partial success is the contract: one bad feature never aborts the batch. The
    fields mirror the single-row error envelope.
    """

    index: int = Field(description="Zero-based position in the submitted features array.")
    reason: BulkRejectReason
    detail: str | None = Field(default=None, description="Human-readable explanation.")
    external_id: str | None = None


class BulkSummary(BaseModel):
    received: int = Field(description="Features in the submitted FeatureCollection.")
    accepted: int = Field(
        description="Features that minted a new geoid or matched an existing geometry."
    )
    rejected: int = Field(description="Features skipped (see ``rejected`` for the reasons).")


class BulkReport(BaseModel):
    """Outcome of a synchronous bulk POST — always 200, partial success.

    Valid geometries are inserted; bad ones are reported with the same reason the
    single-item endpoint returns. Rows with the reason ``time_limit`` were not
    processed; send them again. ``accepted`` + ``rejected`` are disjoint and
    together account for every submitted feature (``summary.received``).
    ``accepted`` may carry the SAME geoid more than once — identical geometries in
    one batch all resolve to the one geoid that geometry mints.
    """

    summary: BulkSummary
    accepted: list[BulkAccepted] = Field(default_factory=list)
    rejected: list[BulkRejected] = Field(default_factory=list)


class ResolveRequest(BaseModel):
    """The geoids to resolve in one POST /bulk_resolve call.

    One malformed id or an empty list rejects the whole request (422): the ids are
    the caller's input, not data the service can partially accept.
    """

    geoids: list[uuid.UUID] = Field(min_length=1)


class ResolveResponse(BaseModel):
    """A GeoJSON FeatureCollection of the resolved geoids — always 200, partial result.

    ``features`` holds each found geoid once, in first-request order, with the same
    body ``GET /{geoid}`` returns. ``not_found`` (an RFC 7946 §6.1 foreign member)
    lists the unknown ids in the same order.
    """

    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[FeatureModel] = Field(default_factory=list)
    not_found: list[str] = Field(
        default_factory=list, description="Requested geoids that resolve to no feature."
    )
