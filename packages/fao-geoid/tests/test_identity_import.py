"""The package mints without the GeoID server installed, and the server re-exports it."""

from __future__ import annotations

import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit

_UNIT_SQUARE = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}


def test_identity_mints_with_the_server_package_blocked():
    script = (
        "import sys; sys.modules['geoid'] = None\n"
        "from fao_geoid._identity import geoid_v2\n"
        f"print(geoid_v2({_UNIT_SQUARE!r}))"
    )
    out = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    ).stdout.strip()

    assert out == "169dc6c3-af8c-80d4-a0b3-436d1bbbde86"


def test_server_modules_re_export_the_package_objects():
    geometry_identity = pytest.importorskip("geoid.domain.geometry_identity")
    identifiers = pytest.importorskip("geoid.domain.identifiers")
    from fao_geoid import _identity

    assert geometry_identity.geoid_v2 is _identity.geoid_v2
    assert geometry_identity.canonical_bytes is _identity.canonical_bytes
    assert identifiers.geoid_from_geom_hash is _identity.geoid_from_geom_hash
