"""Integration: Keycloak-only auth dispatch.

Pins that every rejected credential — malformed, expired, forged, JWKS outage —
returns the SAME byte-identical 401. ``test_authz_scenarios.py`` pins the
sysadmin/non-admin split and ``tests/unit/test_oidc.py`` each claim check.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration


async def test_no_token_is_401(oidc_client):
    resp = await oidc_client.get("/manage/collections")
    assert resp.status_code == 401
    assert resp.headers.get("WWW-Authenticate") == "Bearer"


async def test_other_authorization_scheme_is_anonymous(oidc_client, make_token):
    token = make_token(sub="kc-admin", roles=["geoid.sysadmin"])
    anonymous = await oidc_client.get("/manage/collections")
    resp = await oidc_client.get("/manage/collections", headers={"Authorization": f"Basic {token}"})
    assert resp.status_code == anonymous.status_code == 401
    assert resp.content == anonymous.content
    assert resp.headers == anonymous.headers


async def test_malformed_jwt_gets_identical_401_shape(oidc_client, bearer):
    resp = await oidc_client.get("/manage/collections", headers=bearer("not.a.jwt"))
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Invalid bearer token"}
    assert resp.headers.get("WWW-Authenticate") == "Bearer"


# --- Forgeries and infra failures all collapse onto the same 401 ---------------


async def test_alg_none_forgery_is_401(oidc_client, bearer):
    import time

    import jwt as pyjwt

    claims = {
        "sub": "forged",
        "iss": "https://idp.test/realms/geoid",
        "aud": "geoid-be",
        "exp": int(time.time()) + 300,
    }
    token = pyjwt.encode(claims, None, algorithm="none")
    resp = await oidc_client.get("/manage/collections", headers=bearer(token))
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Invalid bearer token"}


@pytest.fixture
async def jwks_error_client(db_clean):
    """An OIDC-enabled app whose JWKS client fails for every token (IdP outage /
    Cloudflare block). The client must still see only the plain 401."""
    from types import SimpleNamespace

    import jwt as pyjwt
    from httpx import ASGITransport, AsyncClient

    from geoid.config import Settings, get_settings
    from geoid.deps import get_jwks_client
    from geoid.main import create_app

    settings = Settings(
        _env_file=None,
        oidc_issuer="https://idp.test/realms/geoid",
        oidc_jwks_url="https://idp.test/jwks",
    )

    def _raise(_token):
        raise pyjwt.PyJWKClientConnectionError("Fail to fetch data from the url")

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_jwks_client] = lambda: SimpleNamespace(
        get_signing_key_from_jwt=_raise
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


async def test_jwks_outage_is_401(jwks_error_client, make_token, bearer):
    token = make_token(sub="kc-admin", roles=["geoid.sysadmin"])
    resp = await jwks_error_client.get("/manage/collections", headers=bearer(token))
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Invalid bearer token"}


async def test_jwks_outage_does_not_touch_public_operations(
    jwks_error_client, make_token, bearer, unit_square_ccw
):
    headers = bearer(make_token(sub="kc-public"))
    single = await jwks_error_client.post("/items", headers=headers, json=unit_square_ccw)
    assert single.status_code == 201
    batch = {"type": "FeatureCollection", "features": [unit_square_ccw]}
    bulk = await jwks_error_client.post("/items/bulk", headers=headers, json=batch)
    assert bulk.status_code == 200
    resolved = await jwks_error_client.get(f"/{single.json()['geoid']}", headers=headers)
    assert resolved.status_code == 200


_BODY_MARKER = "cf-challenge-marker"


@pytest.fixture
async def jwks_server_client(request, db_clean, monkeypatch, oidc_keypair):
    """An OIDC-enabled app whose REAL ``PyJWKClient`` (one shared instance, as in
    production) fetches a loopback JWKS URL answering 200 with the body selected by
    ``request.param``: the valid key (``kid`` "k1") next to an unusable or a malformed
    one, an HTML page (a Cloudflare challenge in front of the realm), or an empty set.

    Yields ``(http_client, jwks_gets)``; ``jwks_gets`` counts the GETs the loopback
    server saw, proving the fetch reached it rather than a proxy.
    """
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from httpx import ASGITransport, AsyncClient
    from jwt.algorithms import RSAAlgorithm

    from geoid.auth.oidc import RealmJWKClient
    from geoid.config import Settings, get_settings
    from geoid.deps import get_jwks_client
    from geoid.main import create_app

    valid_key = RSAAlgorithm.to_jwk(oidc_keypair[1], as_dict=True) | {"kid": "k1", "use": "sig"}
    malformed_key = {
        "kty": "RSA",
        "kid": _BODY_MARKER,
        "alg": ["RS256"],
        "n": valid_key["n"],
        "e": valid_key["e"],
    }
    content_type, body = {
        "rotation-broken": (
            "application/json",
            # k2 lacks its modulus "n": PyJWT raises InvalidKeyError and skips it.
            json.dumps(
                {"keys": [valid_key, {"kty": "RSA", "kid": "k2", "use": "sig", "e": "AQAB"}]}
            ),
        ),
        "html": ("text/html", f"<html>{_BODY_MARKER}</html>"),
        "malformed-key": ("application/json", json.dumps({"keys": [valid_key, malformed_key]})),
        "empty-set": ("application/json", json.dumps({"keys": []})),
    }[request.param]
    jwks_gets: list[str] = []

    class _JwksHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            jwks_gets.append(self.path)
            payload = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), _JwksHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Lowercase wins over NO_PROXY in urllib's second pass; keeps a developer proxy
        # from intercepting the loopback fetch.
        monkeypatch.setenv("no_proxy", "127.0.0.1")
        jwks_url = f"http://127.0.0.1:{server.server_port}/jwks"

        settings = Settings(
            _env_file=None, oidc_issuer="https://idp.test/realms/geoid", oidc_jwks_url=jwks_url
        )
        app = create_app()
        app.dependency_overrides[get_settings] = lambda: settings
        jwks_client = RealmJWKClient(jwks_url)
        app.dependency_overrides[get_jwks_client] = lambda: jwks_client
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
            yield http_client, jwks_gets
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize(
    ("jwks_server_client", "cause"),
    [
        ("html", "JSONDecodeError"),
        ("malformed-key", "TypeError"),
        ("empty-set", "PyJWKSetError"),
    ],
    indirect=["jwks_server_client"],
)
async def test_unusable_jwks_response_is_shared_401(
    jwks_server_client, cause, make_token, bearer, caplog
):
    import logging

    http_client, jwks_gets = jwks_server_client
    caplog.set_level(logging.WARNING, logger="geoid")
    token = make_token(sub="kc-admin", roles=["geoid.sysadmin"])

    resp = await http_client.get("/manage/collections", headers=bearer(token))
    # Control: a malformed bearer fails as DecodeError before any JWKS fetch.
    control = await http_client.get("/manage/collections", headers=bearer("not.a.jwt"))

    assert jwks_gets == ["/jwks"]
    assert resp.status_code == control.status_code == 401
    assert resp.content == control.content
    assert resp.headers.get("content-type") == control.headers.get("content-type")
    assert resp.headers.get("www-authenticate") == control.headers.get("www-authenticate")
    jwks_errors = [
        r.getMessage()
        for r in caplog.records
        if r.name == "geoid.deps" and r.levelno == logging.ERROR
    ]
    assert jwks_errors == [f"OIDC JWKS failure: Unable to load the JWKS signing keys ({cause})"]
    assert not any(_BODY_MARKER in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("jwks_server_client", ["rotation-broken"], indirect=True)
async def test_unusable_advertised_signing_key_still_alerts_at_error(
    jwks_server_client, make_token, bearer, caplog
):
    # A rotation publishes a malformed new key (k2) next to the valid old one (k1):
    # PyJWT skips k2, so k2 tokens are per-request unknown-kid rejections (WARNING),
    # but the fetch must still raise the ERROR-level JWKS alarm. k1 keeps working.
    import logging

    http_client, _ = jwks_server_client
    caplog.set_level(logging.WARNING, logger="geoid")
    admin = {"sub": "kc-admin", "roles": ["geoid.sysadmin"]}

    new_key = await http_client.get(
        "/manage/collections", headers=bearer(make_token(**admin, kid="k2"))
    )
    old_key = await http_client.get(
        "/manage/collections", headers=bearer(make_token(**admin, kid="k1"))
    )

    assert new_key.status_code == 401
    assert old_key.status_code == 200
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors and set(errors) == {
        "OIDC JWKS failure: signing key 'k2' is unusable (InvalidKeyError)"
    }
    assert [r.getMessage() for r in caplog.records if r.name == "geoid.deps"] == [
        "OIDC token rejected: UnknownSigningKeyError"
    ]


@pytest.mark.parametrize(
    "bad_claim",
    [
        {"exp_delta": -3600},
        {"aud": "some-other-client"},
        {"iss": "https://evil.test/realms/x"},
    ],
    ids=["expired", "wrong-audience", "wrong-issuer"],
)
async def test_rejection_401s_are_byte_identical_across_failure_modes(
    oidc_client, make_token, bearer, bad_claim
):
    # Cross-failure parity asserted as response EQUALITY, not against a literal: a
    # bearer that is not a JWT at all (decode error) and a properly signed JWT with
    # a bad claim must be indistinguishable on the wire.
    not_a_jwt = await oidc_client.get("/manage/collections", headers=bearer("wrong-token"))
    token = make_token(roles=["geoid.sysadmin"], **bad_claim)
    bad_jwt = await oidc_client.get("/manage/collections", headers=bearer(token))
    assert not_a_jwt.status_code == bad_jwt.status_code == 401
    assert not_a_jwt.content == bad_jwt.content
    assert not_a_jwt.headers.get("www-authenticate") == bad_jwt.headers.get("www-authenticate")
    assert not_a_jwt.headers.get("content-type") == bad_jwt.headers.get("content-type")


async def test_non_ascii_bearer_token_is_401_not_500(client):
    # Starlette decodes headers as latin-1, so non-ASCII bytes reach the OIDC
    # validation path as a str; a stray "Bearer café" must be an ordinary 401,
    # never a 500 (an unauthenticated-input crash would break the anti-oracle
    # 401). Value passed as bytes because httpx itself refuses non-ASCII str
    # header values.
    headers = {b"Authorization": "Bearer caf\xe9".encode("latin-1")}
    resp = await client.get("/manage/collections", headers=headers)
    assert resp.status_code == 401
    assert resp.headers.get("WWW-Authenticate") == "Bearer"
