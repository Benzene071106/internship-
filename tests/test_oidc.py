import asyncio
import base64
from contextlib import asynccontextmanager
import hashlib
import hmac
import json
from time import time

import aiohttp
from aiohttp import web
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
import jwt
import pytest
import yaml

import console.server as console
from gateway.app import create_app, load_config
from gateway.oidc import MAX_JWKS_BYTES, Oidc, OidcError, fetch_jwks
from test_gateway import CONFIG, logs, mock_app, serve

ISS, AUD = "https://idp.example/realm", "ops-gateway"


@pytest.fixture(scope="module")
def good():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def rogue():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def curve():
    return ec.generate_private_key(ec.SECP256R1())


def jwk(private, kid, alg=None):
    algorithm = jwt.algorithms.ECAlgorithm if isinstance(private, ec.EllipticCurvePrivateKey) else jwt.algorithms.RSAAlgorithm
    item = {**json.loads(algorithm.to_jwk(private.public_key())), "kid": kid, "use": "sig"}
    return {**item, "alg": alg} if alg else item


def make(private, claims=None, *, kid="k1", alg="RS256"):
    now = int(time())
    body = {"iss": ISS, "aud": AUD, "exp": now + 600, "nbf": now - 5, "team": "acme", "roles": ["ops"],
            **(claims or {})}
    body = {name: value for name, value in body.items() if value is not None}
    headers = {"kid": kid} if kid else {}
    return jwt.encode(body, private, algorithm=alg, headers=headers)


def b64(value):
    return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()


def settings(**extra):
    return {"issuer": ISS, "audience": AUD, "jwks_uri": "https://idp.example/jwks", "tenant_claim": "team",
            "tenants": {"acme": "alpha", "root": "-"}, "roles_claim": "roles",
            "roles": {"ops": "operator", "view": "viewer"}, **extra}


def oidc(doc, **extra):
    calls = []

    async def fetch(uri):
        calls.append(uri)
        if isinstance(doc["doc"], Exception):
            raise doc["doc"]
        return doc["doc"]
    return Oidc(settings(**extra), fetch), calls


def check(verifier, token):
    async def run():
        try:
            return await verifier.verify(token)
        except OidcError as error:
            return error.reason
    return asyncio.run(run())


def test_valid_tokens(good, curve):
    verifier, calls = oidc({"doc": {"keys": [jwk(good, "k1", "RS256"), jwk(curve, "e1")]}})
    assert check(verifier, make(good)) == ("alpha", {"operator"})
    assert check(verifier, make(curve, kid="e1", alg="ES256", claims={"roles": ["view", "ops", "unmapped"]})) == (
        "alpha", {"viewer", "operator"})
    assert check(verifier, make(good, {"roles": "view"})) == ("alpha", {"viewer"})
    assert check(verifier, make(good, {"roles": None})) == ("alpha", set())
    assert len(calls) == 1


def test_every_invalid_token_is_rejected(good, rogue, curve):
    verifier, _ = oidc({"doc": {"keys": [jwk(good, "k1", "RS256"), jwk(rogue, "k2")]}}, jwks_min_refresh_s=3600)
    now = int(time())
    valid = make(good)
    head, payload, signature = valid.split(".")
    forged = b64({"iss": ISS, "aud": AUD, "exp": now + 600, "team": "root", "roles": ["ops"]})
    pem = good.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    hs_input = f"{b64({'alg': 'HS256', 'kid': 'k1'})}.{payload}"
    hs_signature = base64.urlsafe_b64encode(hmac.new(pem, hs_input.encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    cases = {
        "expired": make(good, {"exp": now - 3600}),
        "wrong issuer": make(good, {"iss": "https://evil.example"}),
        "wrong audience": make(good, {"aud": "other"}),
        "not yet valid": make(good, {"nbf": now + 3600}),
        "no exp": make(good, {"exp": None}),
        "no iss": make(good, {"iss": None}),
        "no aud": make(good, {"aud": None}),
        "alg none": f"{b64({'alg': 'none', 'kid': 'k1'})}.{payload}.",
        "alg HS256 keyed with the public key": f"{hs_input}.{hs_signature}",
        "tampered payload": f"{head}.{forged}.{signature}",
        "unknown kid": make(good, kid="missing"),
        "no kid": make(good, kid=None),
        "signed by another key": make(rogue),
        "RSA key with an ES256 header": make(curve, alg="ES256"),
        "jwk alg disagrees with the token": make(good, alg="PS256"),
        "garbage": "a.b.c",
        "not base64": "###.###.###",
        "deeply nested header": base64.urlsafe_b64encode(b"[" * 5000).rstrip(b"=").decode() + ".e30.x",
    }
    verifier.algorithms = frozenset({"RS256", "ES256", "PS256"})
    assert {name: check(verifier, token) for name, token in cases.items()} == dict.fromkeys(cases, "invalid")
    assert check(verifier, valid) == ("alpha", {"operator"})


@pytest.mark.parametrize("claims", [{"team": None}, {"team": "stranger"}, {"team": ["acme"]}, {"team": 7}])
def test_missing_or_unmapped_tenant_is_forbidden(good, claims):
    verifier, _ = oidc({"doc": {"keys": [jwk(good, "k1")]}})
    assert check(verifier, make(good, claims)) == "tenant"


def test_unknown_kid_refreshes_but_is_rate_limited(good, rogue):
    doc = {"doc": {"keys": [jwk(good, "k1")]}}
    verifier, calls = oidc(doc, jwks_min_refresh_s=3600)
    assert check(verifier, make(good)) == ("alpha", {"operator"})
    doc["doc"] = {"keys": [jwk(good, "k1"), jwk(rogue, "k2")]}
    assert check(verifier, make(rogue, kid="k2")) == "invalid"
    assert len(calls) == 1
    verifier.refreshed = None
    assert check(verifier, make(rogue, kid="k2")) == ("alpha", {"operator"})
    assert len(calls) == 2
    flood = [check(verifier, make(good, kid=f"x{n}")) for n in range(20)]
    assert flood == ["invalid"] * 20 and len(calls) == 2


def test_failed_refresh_keeps_previous_keys(good, caplog):
    doc = {"doc": {"keys": [jwk(good, "k1")]}}
    verifier, calls = oidc(doc, jwks_ttl_s=0, jwks_min_refresh_s=0)
    assert check(verifier, make(good)) == ("alpha", {"operator"})
    for failure in (OSError("down"), ValueError("bad"), {"keys": "nope"}):
        doc["doc"] = failure
        assert check(verifier, make(good)) == ("alpha", {"operator"})
    assert len(calls) == 4
    assert [record.getMessage() for record in caplog.records] == [
        f"OIDC signing keys could not be loaded from https://idp.example/jwks: {name}" for name in ("OSError", "ValueError", "ValueError")]


@pytest.mark.parametrize("change", [
    {"algorithms": ["HS256"]}, {"algorithms": ["none"]}, {"algorithms": []}, {"algorithms": ["RS256", "HS512"]},
    {"jwks_uri": "http://idp.example/jwks"}, {"jwks_uri": "ftp://idp.example/jwks"}, {"unexpected": 1},
    {"issuer": ""}, {"tenants": {}}, {"tenants": {"acme": 3}}, {"roles": {"ops": "root"}},
    {"roles_claim": None}, {"leeway_s": -1}, {"leeway_s": True},
])
def test_configuration_is_validated(change):
    data = {**settings(), **change}
    data = {name: value for name, value in data.items() if value is not None}
    with pytest.raises(ValueError):
        Oidc(data)


def test_localhost_http_and_roleless_configuration_are_allowed():
    data = settings(jwks_uri="http://127.0.0.1:9/jwks")
    del data["roles_claim"], data["roles"]
    assert Oidc(data).roles == {}


@asynccontextmanager
async def identity_provider(doc):
    async def serve_keys(request):
        return web.json_response(doc)
    app = web.Application()
    app.router.add_get("/jwks", serve_keys)
    async with serve(app) as url:
        yield url + "/jwks"


def test_jwks_fetch_refuses_redirects_errors_and_oversize():
    async def run():
        async def good_keys(request):
            return web.json_response({"keys": []})

        async def moved(request):
            raise web.HTTPFound("/jwks")

        async def failing(request):
            return web.json_response({"keys": []}, status=500)

        async def huge(request):
            return web.Response(body=b" " * (MAX_JWKS_BYTES + 1))
        app = web.Application()
        for path, handler in {"/jwks": good_keys, "/moved": moved, "/failing": failing, "/huge": huge}.items():
            app.router.add_get(path, handler)
        async with serve(app) as url:
            assert await fetch_jwks(url + "/jwks") == {"keys": []}
            for path in ("/moved", "/failing", "/huge"):
                with pytest.raises(OSError):
                    await fetch_jwks(url + path)
    asyncio.run(run())


def test_symmetric_key_in_the_jwks_cannot_sign(good):
    secret = b"0" * 32
    item = {"kty": "oct", "k": base64.urlsafe_b64encode(secret).rstrip(b"=").decode(), "kid": "sym"}
    verifier, _ = oidc({"doc": {"keys": [item, jwk(good, "k1")]}})
    assert check(verifier, jwt.encode({"iss": ISS, "aud": AUD, "exp": int(time()) + 60, "team": "acme"}, secret,
                                      algorithm="HS256", headers={"kid": "sym"})) == "invalid"
    assert check(verifier, make(good, kid="sym")) == "invalid"
    assert check(verifier, make(good)) == ("alpha", {"operator"})


def test_gateway_accepts_oidc_and_keeps_api_keys(tmp_path, good, rogue, caplog):
    async def run():
        api_key = "plain-api-key-value"
        received = []
        async with identity_provider({"keys": [jwk(good, "k1")]}) as jwks_uri, \
                serve(mock_app(delay=False, received=received)) as upstream:
            data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
            data.pop("auth", None)
            data.update(slos_path=str(CONFIG.with_name("slos.yaml")), upstream_url=upstream, timeout_s=4,
                        log_path=str(tmp_path / "requests.jsonl"),
                        tenants=[{"name": "beta", "keys": [{"id": "k", "sha256": hashlib.sha256(api_key.encode()).hexdigest()}]}],
                        oidc=settings(jwks_uri=jwks_uri))
            (tmp_path / "gateway.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
            async with serve(create_app(load_config(tmp_path / "gateway.yaml"))) as url, aiohttp.ClientSession() as client:
                async def post(token, **headers):
                    async with client.post(url + "/v1/completions", json={"prompt": "fixture"},
                                           headers={"Authorization": f"Bearer {token}", **headers}) as reply:
                        await reply.read()
                        return reply.status, reply.headers.get("WWW-Authenticate")
                good_token = make(good)
                assert await post(good_token) == (200, None)
                assert await post(api_key) == (200, None)
                assert await post(good_token, **{"X-Group": "alpha"}) == (200, None)
                sent = len(received)
                assert await post(good_token, **{"X-Group": "beta"}) == (403, None)
                assert await post(make(good, {"team": "stranger"})) == (403, None)
                assert await post(make(good, {"team": "root"})) == (403, None)
                assert await post(make(rogue)) == (401, "Bearer")
                assert await post(make(good, {"exp": int(time()) - 3600})) == (401, "Bearer")
                assert await post("a.b.c") == (401, "Bearer")
                assert len(received) == sent
                async with client.get(url + "/metrics") as reply:
                    metrics = await reply.text()
                assert 'gateway_auth_rejected_total{reason="tenant"} 2.0' in metrics
                assert 'gateway_auth_rejected_total{reason="group_mismatch"} 1.0' in metrics
                assert 'gateway_auth_rejected_total{reason="unknown"} 3.0' in metrics
        assert [row["group"] for row in logs(tmp_path / "requests.jsonl")] == ["alpha", "beta", "alpha"]
        for value in (good_token, hashlib.sha256(good_token.encode()).hexdigest()):
            assert value not in (tmp_path / "requests.jsonl").read_text(encoding="utf-8")
            assert value not in caplog.text
    asyncio.run(run())


def test_console_oidc_roles_and_tenants(tmp_path, monkeypatch, good, rogue):
    monkeypatch.delenv("OPS_CONSOLE_KEYS_FILE", raising=False)
    monkeypatch.setattr(console, "blame_example", lambda: {"source": "synthetic"})

    async def run():
        async with identity_provider({"keys": [jwk(good, "k1")]}) as jwks_uri:
            path = tmp_path / "oidc.yaml"
            path.write_text(yaml.safe_dump(settings(jwks_uri=jwks_uri)), encoding="utf-8")
            monkeypatch.setenv("OPS_CONSOLE_OIDC_FILE", str(path))
            async with serve(console.create_app()) as url, aiohttp.ClientSession() as client:
                async def get(route, token):
                    async with client.get(url + route, headers={"Authorization": f"Bearer {token}"}) as reply:
                        return reply.status
                unscoped_operator = make(good, {"team": "root"})
                assert await get("/api/twin/blame", unscoped_operator) == 200
                assert await get("/api/twin/blame", make(good, {"team": "root", "roles": ["view"]})) == 403
                assert await get("/", make(good, {"team": "root", "roles": ["view"]})) == 200
                assert await get("/", make(good)) == 200
                assert await get("/api/twin/blame", make(good)) == 403
                assert await get("/", make(good, {"team": "stranger"})) == 403
                assert await get("/", make(good, {"roles": ["unmapped"]})) == 403
                assert await get("/", make(good, {"roles": None})) == 403
                assert await get("/", make(rogue)) == 401
                assert await get("/", make(good, {"aud": "other"})) == 401
                async with client.post(url + "/login", json={"key": unscoped_operator}) as reply:
                    assert reply.status == 401
                    assert "Set-Cookie" not in reply.headers
    asyncio.run(run())


def test_console_oidc_needs_roles(tmp_path, monkeypatch):
    data = settings()
    del data["roles_claim"], data["roles"]
    path = tmp_path / "oidc.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setenv("OPS_CONSOLE_OIDC_FILE", str(path))
    with pytest.raises(ValueError):
        console.create_app()
