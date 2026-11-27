"""fao-geoid: compute GeoID identifiers offline, and resolve or register them online.

``mint``/``mint_many`` need nothing beyond the standard library for GeoJSON-like
inputs; WKT input and ``check_valid=True`` need ``fao-geoid[geometry]``. ``Client``
needs ``fao-geoid[http]`` and is imported on first use, so ``import fao_geoid``
never loads httpx.
"""

from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any

try:
    __version__ = version("fao-geoid")
except PackageNotFoundError:  # uninstalled source tree
    __version__ = "0.0.0+unknown"

from fao_geoid._identity import RECIPE_VERSION
from fao_geoid._inputs import GeometryLike, ManyGeometries, SupportsGeoInterface
from fao_geoid._mint import mint, mint_many
from fao_geoid._types import (
    APIError,
    BulkAccepted,
    BulkRejected,
    BulkReport,
    BulkSummary,
    Feature,
    GeoIDError,
    InvalidGeometryError,
    MintResponse,
    NotFoundError,
    ResolveResponse,
    TransportError,
)

if TYPE_CHECKING:
    from fao_geoid._client import Client as Client


def __getattr__(name: str) -> Any:
    if name == "Client":
        from fao_geoid._client import Client

        return Client
    raise AttributeError(f"module 'fao_geoid' has no attribute {name!r}")


__all__ = [
    "RECIPE_VERSION",
    "APIError",
    "BulkAccepted",
    "BulkRejected",
    "BulkReport",
    "BulkSummary",
    # "Client" is left out so ``from fao_geoid import *`` works without the http extra.
    "Feature",
    "GeoIDError",
    "GeometryLike",
    "InvalidGeometryError",
    "ManyGeometries",
    "MintResponse",
    "NotFoundError",
    "ResolveResponse",
    "SupportsGeoInterface",
    "TransportError",
    "__version__",
    "mint",
    "mint_many",
]
