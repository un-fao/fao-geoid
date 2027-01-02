"""Unit tests for configuration derivation."""

from __future__ import annotations

import os

import pytest
from pydantic import ValidationError

from geoid.config import DatabaseSettings, Settings

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    # Integration fixtures and deploy shells export GEOID_* into os.environ; clear
    # them all so these derivation tests see code defaults and run order-independently.
    for key in [k for k in os.environ if k.upper().startswith("GEOID_")]:
        monkeypatch.delenv(key)


def _settings(**overrides) -> Settings:
    # _env_file=None so a developer's local .env never leaks into the assertions.
    return Settings(_env_file=None, **overrides)


def test_base_url_clean_strips_trailing_slash():
    settings = _settings(base_url="https://data.fao.org/")
    assert settings.base_url_clean == "https://data.fao.org"


@pytest.mark.parametrize("given", ["geoid", "/geoid", "/geoid/", "  /geoid  "])
def test_root_path_is_normalised_to_leading_slash_no_trailing(given):
    assert _settings(root_path=given).root_path == "/geoid"


def test_base_url_clean_includes_root_path():
    # The minted URI/OGC-link prefix must carry the proxy sub-path to stay resolvable.
    settings = _settings(base_url="https://data.example.org", root_path="/geoid")
    assert settings.base_url_clean == "https://data.example.org/geoid"


def test_oidc_leeway_default_is_30_seconds():
    assert _settings().oidc_leeway_seconds == 30


def test_swagger_oauth2_defaults_off():
    s = _settings()
    assert s.swagger_oauth2_enabled is False
    assert s.swagger_oauth2_client_id == "geoid-fe"


def test_bulk_max_features_default_is_1000():
    # The synchronous bulk POST is sized for hundreds-to-a-few-thousand geometries.
    assert _settings().bulk_max_features == 1_000


def test_bulk_time_limit_default_is_120_seconds():
    assert _settings().bulk_time_limit_ms == 120_000


def test_bulk_resolve_max_geoids_default_is_1000():
    assert _settings().bulk_resolve_max_geoids == 1_000


@pytest.mark.parametrize("environment", ["review", "production"])
def test_missing_oidc_outside_development_is_rejected(environment):
    # A deployed environment must never boot with zero authentication paths.
    with pytest.raises(ValidationError):
        _settings(environment=environment)


@pytest.mark.parametrize("environment", ["review", "production"])
def test_issuer_alone_outside_development_is_rejected(environment):
    # Half-configured OIDC (issuer without JWKS URL) leaves oidc_enabled false.
    with pytest.raises(ValidationError):
        _settings(environment=environment, oidc_issuer="https://idp.fao.org/realms/geoid")


@pytest.mark.parametrize("environment", ["review", "production"])
def test_configured_oidc_outside_development_is_allowed(environment):
    settings = _settings(
        environment=environment,
        oidc_issuer="https://idp.fao.org/realms/geoid",
        oidc_jwks_url="https://idp.fao.org/realms/geoid/protocol/openid-connect/certs",
    )
    assert settings.environment == environment
    assert settings.oidc_enabled is True


def test_development_needs_no_oidc():
    settings = _settings()
    assert settings.environment == "development"
    assert settings.oidc_enabled is False


@pytest.mark.parametrize("environment", ["review", "production"])
def test_database_settings_needs_no_oidc_outside_development(monkeypatch, environment):
    # The regression pin: the migrate job constructs DatabaseSettings with no
    # OIDC config mounted; that must never trip the OIDC-required guard.
    monkeypatch.setenv("GEOID_ENVIRONMENT", environment)

    settings = DatabaseSettings(_env_file=None)

    assert settings.database_url


def test_database_settings_excludes_app_level_fields():
    # Structural pin: app-layer config must not creep onto the DB-layer surface.
    for field in (
        "oidc_issuer",
        "environment",
        "base_url",
        "bulk_max_features",
        "bulk_time_limit_ms",
        "bulk_resolve_max_geoids",
        "resolver_cache_max_age",
    ):
        assert field not in DatabaseSettings.model_fields


def test_settings_inherits_database_fields():
    assert _settings().db_pool_size == 10


def test_validation_errors_never_echo_the_database_url(monkeypatch):
    # A model-level error (missing OIDC outside development) would otherwise print
    # the tail of the input dict, which ends with the database URL and its password.
    monkeypatch.setenv("GEOID_ENVIRONMENT", "production")
    with pytest.raises(ValidationError) as excinfo:
        _settings(database_url="postgresql+asyncpg://geoid:pw@127.0.0.1:5432/geoid")
    message = str(excinfo.value)
    assert "OIDC is not configured" in message
    assert "pw@" not in message
    assert "127.0.0.1" not in message
