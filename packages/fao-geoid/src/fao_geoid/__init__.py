"""fao-geoid: compute GeoID identifiers offline, and resolve or register them online."""

from importlib.metadata import PackageNotFoundError, version

from fao_geoid._identity import RECIPE_VERSION

try:
    __version__ = version("fao-geoid")
except PackageNotFoundError:  # uninstalled source tree
    __version__ = "0.0.0+unknown"

__all__ = ["RECIPE_VERSION", "__version__"]
