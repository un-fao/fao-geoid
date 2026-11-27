"""The golden-vector corpus pins the shipped recipe on every platform and Python.

The corpus lives with the server (scripts/data); these tests run from a checkout,
including against an installed wheel.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from fao_geoid import InvalidGeometryError, mint
from fao_geoid._identity import canonical_bytes, geoid_from_geom_hash

pytestmark = pytest.mark.unit

_CORPUS = Path(__file__).resolve().parents[3] / "scripts" / "data" / "dedup_golden_vectors_v2.json"
_VECTORS = json.loads(_CORPUS.read_text())["vectors"]
_HASH = [v for v in _VECTORS if v["expect"] == "hash"]
_ERROR = [v for v in _VECTORS if v["expect"] == "error"]


def test_corpus_has_both_kinds():
    assert _HASH and _ERROR


@pytest.mark.parametrize("vector", _HASH, ids=lambda v: v["name"])
def test_mint_matches_the_pinned_digest(vector):
    digest = bytes.fromhex(vector["sha256"])

    assert hashlib.sha256(canonical_bytes(vector["geojson"])).digest() == digest
    assert mint(vector["geojson"]) == geoid_from_geom_hash(digest)


@pytest.mark.parametrize("vector", [v for v in _HASH if v.get("wkt")], ids=lambda v: v["name"])
def test_wkt_twin_mints_the_same_geoid(vector):
    pytest.importorskip("shapely")
    assert mint(vector["wkt"]) == mint(vector["geojson"])


@pytest.mark.parametrize("vector", _ERROR, ids=lambda v: v["name"])
def test_error_vectors_are_rejected(vector):
    with pytest.raises(InvalidGeometryError):
        mint(vector["geojson"])
