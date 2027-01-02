"""Unit test: the package version is derived from metadata, never hand-maintained."""

from __future__ import annotations

from importlib.metadata import version

import pytest

import geoid

pytestmark = pytest.mark.unit


def test_version_is_derived_from_installed_metadata():
    assert geoid.__version__ == version("geoid")
