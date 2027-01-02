"""Unit tests for geoid derivation + URI derivation."""

from __future__ import annotations

import uuid

import pytest

from geoid.domain import identifiers

pytestmark = pytest.mark.unit


def test_uri_derivation_strips_trailing_slash():
    value = uuid.UUID("019e9976-974c-7d01-b2b6-299f41d9d29c")
    assert (
        identifiers.uri_for(value, "https://data.fao.org/")
        == "https://data.fao.org/019e9976-974c-7d01-b2b6-299f41d9d29c"
    )


# --- Deterministic geoid: UUIDv8 derived from the geometry's SHA-256 geom_hash ----
# geoid_from_geom_hash MUST stay byte-identical to the SQL function of the same name
# (migration 0004) — the Python and DB derivations are the same identity.

# SHA-256 of the canonical baseline_unit_square under recipe v2 (the golden-vector
# corpus, scripts/data/dedup_golden_vectors_v2.json).
_BASELINE_UNIT_SQUARE_SHA256 = "169dc6c3af8c30d4a0b3436d1bbbde865626ff1d7e48195b14fcf563dc4663c1"


@pytest.mark.parametrize(
    ("digest", "geoid"),
    [
        (_BASELINE_UNIT_SQUARE_SHA256, "169dc6c3-af8c-80d4-a0b3-436d1bbbde86"),
        # Here both stamps change bits, and the digest's second half is the other value.
        ("ff" * 16 + "00" * 16, "ffffffff-ffff-8fff-bfff-ffffffffffff"),
        ("00" * 16 + "ff" * 16, "00000000-0000-8000-8000-000000000000"),
    ],
)
def test_geoid_from_geom_hash_known_answer(digest, geoid):
    # Pins the exact byte layout (first 16 bytes of the SHA-256, version=8 + variant
    # stamped) so any change to the stamping surfaces as identity drift.
    assert str(identifiers.geoid_from_geom_hash(bytes.fromhex(digest))) == geoid


def test_geoid_from_geom_hash_rejects_short_input():
    with pytest.raises(ValueError, match="at least 16 bytes"):
        identifiers.geoid_from_geom_hash(b"\x00" * 15)
