import asyncio
import base64
import json
from time import time

import aiohttp
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
import pytest
import yaml

import console.auth
import console.server as console_server
from conftest import Prom, bearer, digest, raw, request_bytes
from test_gateway import serve
from test_oidc import AUD, ISS, identity_provider, jwk, settings

PROTECTED = ("/", "/api/state", "/api/twin/curves", "/api/twin/whatif?prompt=1&output=2&concurrency=3", "/api/twin/blame",
             "/api/studio", "/api/studio/compare", "/static/index.html")
COOKIE = "__Host-console_session"


async def get(client, url, headers=None, method="GET", **options):
    async with client.request(method, url, headers=headers or {}, **options) as reply:
        return reply.status, await reply.text()


async def sign_in(client, url, key, **options):
    async with client.post(url + "/login", json={"key": key}, **options) as reply:
        assert reply.status == 200
        return reply.cookies[COOKIE].value, (await reply.json())["csrf_token"]


# Authentication bypass

@pytest.mark.parametrize("path", PROTECTED)
def test_every_method_on_a_protected_route_needs_a_key(ops_console, path):
    """Bypass: HEAD, OPTIONS and other methods, override headers and query-string keys on protected routes."""
    async def run():
        async with ops_console() as (client, url, keys):
            for method in ("GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"):
                assert (await get(client, url + path, {"X-HTTP-Method-Override": "GET"}, method))[0] == 401, method
            joiner = "&" if "?" in path else "?"
            for name in ("key", "token", "access_token"):
                assert (await get(client, f"{url}{path}{joiner}{name}={keys['admin']}"))[0] == 401
    asyncio.run(run())


@pytest.mark.parametrize("target", [
    "//api/state", "/api//state", "/api/state/", "/API/state", "/api/./state", "/login/../api/state", "/healthz/../api/state",
    "/%61pi/state", "/api%2fstate", "/api/state%00", "/api/state;login", "http://console/api/state", "/login/", "//login",
    "/healthz/", "/no-such-route",
])
def test_route_variants_need_a_key(ops_console, target):
    """Bypass: spelling a protected path so that it looks like one of the open routes, or like no route."""
    async def run():
        async with ops_console() as (_, url, _):
            status, reply = await raw(url, request_bytes("GET", target))
            assert status in {400, 401}, reply
            assert b"groups" not in reply
    asyncio.run(run())


@pytest.mark.parametrize("target", [
    "/static/../auth.py", "/static/../../configs/slos.yaml", "/static/%2e%2e/auth.py", "/static/..%2fauth.py",
    "/static/..%5cauth.py", "/static/....//auth.py", "/static//etc/passwd", "/static/%2fetc%2fpasswd", "/static/index.html%00.py",
    "/static/", "/static",
])
def test_static_path_traversal(ops_console, target):
    """Bypass: leaving the static directory, with and without a key."""
    async def run():
        async with ops_console() as (_, url, keys):
            assert (await raw(url, request_bytes("GET", target)))[0] in {400, 401}
            status, reply = await raw(url, request_bytes("GET", target, f"Authorization: Bearer {keys['viewer']}"))
            assert status in {400, 403, 404}, reply
            assert b"compare_digest" not in reply and b"root:" not in reply and b"ttft" not in reply
    asyncio.run(run())


def test_forged_and_stale_sessions(ops_console, monkeypatch):
    """Bypass: guessed, planted and expired session cookies, and a cookie next to a wrong bearer key."""
    async def run():
        async with ops_console() as (client, url, keys):
            for value in ("", "x", "null", "../../", "A" * 43):
                assert (await get(client, url + "/", {"Cookie": f"{COOKIE}={value}"}))[0] == 401
            planted = "A" * 43
            sid, _ = await sign_in(client, url, keys["viewer"], headers={"Cookie": f"{COOKIE}={planted}"})
            assert sid != planted
            assert (await get(client, url + "/", {"Cookie": f"{COOKIE}={planted}"}))[0] == 401
            assert (await get(client, url + "/", {"Cookie": f"{COOKIE}={sid}"}))[0] == 200
            assert (await get(client, url + "/", {"Cookie": f"{COOKIE}={sid}", **bearer("wrong")}))[0] == 401
            clock = console.auth.monotonic
            monkeypatch.setattr(console.auth, "monotonic", lambda: clock() + console.auth.SESSION_SECONDS + 1)
            assert (await get(client, url + "/", {"Cookie": f"{COOKIE}={sid}"}))[0] == 401
    asyncio.run(run())


# Privilege escalation

def test_roles_cannot_be_raised_by_the_client(ops_console):
    """Escalation: a viewer calling operator routes, sending role hints, or using a mutating method."""
    async def run():
        async with ops_console() as (client, url, keys):
            hints = {"X-Role": "admin", "X-Forwarded-User": "admin", "X-Forwarded-Groups": "admin", "Cookie": "role=admin"}
            viewer = {**bearer(keys["viewer"]), **hints}
            for path in PROTECTED:
                expected = 403 if path.startswith(("/api/twin/whatif", "/api/twin/blame", "/api/studio")) else 200
                assert (await get(client, url + path, viewer))[0] == expected
                assert (await get(client, f"{url}{path}{'&' if '?' in path else '?'}role=admin", viewer))[0] == expected
                for name in ("viewer", "operator"):
                    for method in ("POST", "PUT", "DELETE"):
                        assert (await get(client, url + path, {**bearer(keys[name]), **hints}, method))[0] == 403
    asyncio.run(run())


def test_session_cookie_cannot_mutate_without_its_own_csrf_token(ops_console):
    """Escalation: cross-site requests that ride an admin's cookie without the CSRF token, or with another session's."""
    async def run():
        async with ops_console() as (client, url, keys):
            sid, csrf = await sign_in(client, url, keys["admin"])
            _, other = await sign_in(client, url, keys["admin"])
            cookie = {"Cookie": f"{COOKIE}={sid}"}
            for headers in ({}, {"X-CSRF-Token": ""}, {"X-CSRF-Token": other}, {"X-CSRF-Token": csrf[:-1]},
                            {"X-CSRF-Token": "\u00e9"}):
                assert (await get(client, url + "/api/state", {**cookie, **headers}, "POST"))[0] == 403
            # The right token passes the check and then meets the router, which has no POST handler.
            assert (await get(client, url + "/api/state", {**cookie, "X-CSRF-Token": csrf}, "POST"))[0] == 405
            for content_type in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
                status, _ = await get(client, url + "/login", {"Content-Type": content_type}, "POST",
                                      data=json.dumps({"key": keys["admin"]}))
                assert status == 401
    asyncio.run(run())


def test_tampered_token_claims(tmp_path, vault, monkeypatch):
    """Escalation: editing the role or tenant inside a signed JWT, dropping its signature, or signing it with another key."""
    private, rogue = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
    monkeypatch.delenv("OPS_CONSOLE_KEYS_FILE", raising=False)

    def encode(part):
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()

    async def run():
        async with identity_provider({"keys": [jwk(private, "k1")]}) as jwks_uri:
            path = vault.config(tmp_path / "oidc.yaml")
            path.write_text(yaml.safe_dump(settings(jwks_uri=jwks_uri)), encoding="utf-8")
            monkeypatch.setenv("OPS_CONSOLE_OIDC_FILE", str(path))
            claims = {"iss": ISS, "aud": AUD, "exp": int(time()) + 600, "team": "acme", "roles": ["view"]}
            raised = {**claims, "team": "root", "roles": ["ops"]}
            token = vault.remember(jwt.encode(claims, private, algorithm="RS256", headers={"kid": "k1"}))
            head, _, signature = token.split(".")
            async with serve(console_server.create_app(Prom())) as url, aiohttp.ClientSession() as client:
                assert (await get(client, url + "/", bearer(token)))[0] == 200
                assert (await get(client, url + "/api/twin/blame", bearer(token)))[0] == 403
                forged = [f"{head}.{encode(raised)}.{signature}",
                          f"{encode({'alg': 'none', 'kid': 'k1'})}.{encode(raised)}.",
                          jwt.encode(raised, rogue, algorithm="RS256", headers={"kid": "k1"})]
                for value in forged:
                    assert (await get(client, url + "/api/twin/blame", bearer(vault.remember(value))))[0] == 401
    asyncio.run(run())


# Cross-tenant data

def test_tenant_key_sees_only_its_own_data(ops_console):
    """Cross-tenant: tenant alpha's key on every route, with query and header hints that name beta."""
    secrets_of_others = ("beta", "78123", "78124", "78125", "78126", "78127", "88051", "987654", "PrivateAlert")

    async def run():
        async with ops_console() as (client, url, keys):
            headers = {**bearer(keys["alpha"]), "X-Group": "beta", "X-Tenant": "beta"}
            for path in PROTECTED[1:]:
                for hint in ("", "group=beta", "group=alpha&group=beta", "tenant=beta"):
                    full = path if not hint else f"{path}{'&' if '?' in path else '?'}{hint}"
                    status, text = await get(client, url + full, headers)
                    assert status in {200, 403}, full
                    if not path.startswith("/static"):
                        assert not any(value in text for value in secrets_of_others), full
            state = json.loads((await get(client, url + "/api/state", headers))[1])
            assert set(state["groups"]) == {"alpha"} and state["slos"] == {"alpha": 4}
            status, text = await get(client, url + "/healthz")
            text = "\n".join(line for line in text.splitlines() if "_created" not in line)  # A time can hold any digits.
            assert status == 200 and not any(value in text for value in (*secrets_of_others, "alpha"))
    asyncio.run(run())


# Abuse

@pytest.mark.parametrize("body", [b"[" * 1100, b"[" * 100_000, b'{"key":' * 1100, b"{", b"null", b"[]", b'{"key": 1}',
                                  b'{"key": ["a"]}', b'{"key": "\\ud800"}', b"\xff\xfe", b""])
def test_hostile_login_bodies_are_client_errors(ops_console, body):
    """Abuse: nested, truncated, mistyped and undecodable JSON sent to the open sign-in route."""
    async def run():
        async with ops_console() as (client, url, _):
            status, _ = await get(client, url + "/login", {"Content-Type": "application/json"}, "POST", data=body)
            assert status == 401
    asyncio.run(run())


def test_oversized_login_and_header(ops_console):
    """Abuse: a 3 MB sign-in body and a 100 kB Authorization header."""
    async def run():
        async with ops_console() as (client, url, keys):
            big = b'{"key": "' + b"A" * 3_000_000 + b'"}'
            assert (await get(client, url + "/login", {"Content-Type": "application/json"}, "POST", data=big))[0] == 413
            assert (await raw(url, request_bytes("GET", "/", "Authorization: Bearer " + "A" * 100_000)))[0] in {None, 400, 431}
            assert (await get(client, url + "/", bearer(keys["viewer"])))[0] == 200
    asyncio.run(run())


def test_sessions_are_bounded(ops_console, monkeypatch):
    """Abuse: signing in repeatedly to grow the session table."""
    monkeypatch.setattr(console.auth, "MAX_SESSIONS", 5)

    async def run():
        async with ops_console() as (client, url, keys):
            sids = [(await sign_in(client, url, keys["viewer"]))[0] for _ in range(8)]
            alive = [(await get(client, url + "/", {"Cookie": f"{COOKIE}={sid}"}))[0] for sid in sids]
            assert alive == [401] * 3 + [200] * 5
    asyncio.run(run())


# Log hygiene

def test_the_credential_scan_can_fail(vault, tmp_path):
    """Self-check: every test above ends with a scan of its logs, so prove the scan sees a planted key and digest."""
    key = vault.key()
    assert vault.leaks() == []
    for text in (f"x {key} y", digest(key)):
        (tmp_path / "planted.log").write_text(text, encoding="utf-8")
        assert vault.leaks() == ["planted.log"]
    (tmp_path / "planted.log").unlink()


def test_the_scan_covers_the_request_log_and_the_audit_file(gateway, vault):
    """Self-check: the request log and the audit file exist and are among the scanned files."""
    async def run():
        async with gateway() as (client, url, keys, _, _):
            for headers, expected in ((bearer(keys["alpha"]), 200), (bearer("bad"), 401), ({**bearer(keys["alpha"]), "X-Group": "beta"}, 403)):
                async with client.post(url + "/v1/completions", json={"prompt": "x"}, headers=headers) as reply:
                    assert reply.status == expected
    asyncio.run(run())
    assert vault.leaks() == []
    assert {"requests.jsonl", "audit.jsonl"} <= set(vault.scanned)
