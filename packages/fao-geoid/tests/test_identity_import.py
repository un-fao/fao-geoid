"""The server re-exports the package's identity objects."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit


def test_server_modules_re_export_the_package_objects():
    geometry_identity = pytest.importorskip("geoid.domain.geometry_identity")
    identifiers = pytest.importorskip("geoid.domain.identifiers")
    from fao_geoid import _identity

    assert geometry_identity.geoid_v2 is _identity.geoid_v2
    assert geometry_identity.canonical_bytes is _identity.canonical_bytes
    assert identifiers.geoid_from_geom_hash is _identity.geoid_from_geom_hash
