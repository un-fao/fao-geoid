"""fao-geoid: compute GeoID identifiers offline, and resolve or register them online."""

from importlib.metadata import PackageNotFoundError, version

from fao_geoid._identity import RECIPE_VERSION
from fao_geoid._inputs import GeometryLike, ManyGeometries, SupportsGeoInterface
from fao_geoid._mint import mint, mint_many
from fao_geoid._types import GeoIDError, InvalidGeometryError

try:
    __version__ = version("fao-geoid")
except PackageNotFoundError:  # uninstalled source tree
    __version__ = "0.0.0+unknown"

__all__ = [
    "RECIPE_VERSION",
    "GeoIDError",
    "GeometryLike",
    "InvalidGeometryError",
    "ManyGeometries",
    "SupportsGeoInterface",
    "__version__",
    "mint",
    "mint_many",
]
