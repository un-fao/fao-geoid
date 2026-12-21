"""The identity recipe is frozen: its source bytes are pinned (ADR-011)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from fao_geoid import _identity

pytestmark = pytest.mark.unit

_PINNED_SHA256 = "628958ba75f92130e692069caed9c3a8249dc52c39ca28ea5237fba5339115c6"


def test_identity_source_matches_the_pinned_digest():
    digest = hashlib.sha256(Path(_identity.__file__).read_bytes()).hexdigest()

    assert digest == _PINNED_SHA256, (
        "fao_geoid/_identity.py changed. The identity recipe is frozen: every edit, "
        "including an optimization or a reformat, can change geoids. Read ADR-011 "
        "(docs/adr/ADR-011-python-client.md in the GeoID repository) before touching it."
    )
