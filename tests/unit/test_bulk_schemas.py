"""Unit tests for the bulk request/response schemas."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from geoid.schemas.place import BulkFeatureCollection, BulkRejected

pytestmark = pytest.mark.unit


def test_envelope_rejects_wrong_type():
    with pytest.raises(ValidationError):
        BulkFeatureCollection(type="Feature", features=[{"type": "Feature"}])


def test_envelope_keeps_features_as_raw_dicts():
    # Each feature is validated in the service, so a malformed one is one rejected row.
    features = [{"anything": True}, {"type": "Feature"}]
    assert BulkFeatureCollection(type="FeatureCollection", features=features).features == features


def test_reject_reasons_no_longer_include_geometry_conflict():
    # Mint is idempotent: a duplicate geometry is ACCEPTED with the incumbent
    # geoid, so the reason no longer exists at the schema level.
    with pytest.raises(ValidationError):
        BulkRejected(index=0, reason="geometry_conflict")
