"""Attack the TLS deployment from outside, with sign-in on, and record every answer. Our own test, not an independent one.

    python tests/attack_stack.py --out docs/evidence/security_phase1_<commit>.json [--no-build]

Not part of the test suite. It needs Linux, Docker Compose and OpenSSL, and the free ports 8000, 9090, 18080, 18443 and 18446.
Rules: docs/evidence/security_phase1_prereg.md. vLLM, Prometheus and the identity provider are stand-ins in this process.
"""
import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qsl, urlsplit

import aiohttp
from aiohttp import web
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "tests/security")]
from deploy_login_check import HOST, certificate  # noqa: E402

SITE, TEXT, CHAT = "https://localhost:18443", "/v1/completions", "/v1/chat/completions"
ISSUER = f"https://{HOST}:18446"
COMPOSE = ["docker", "compose", "-p", "ops-attack", "-f", str(ROOT / "monitoring/deploy/compose.yml")]
CEILING, FLOOD_LIMIT, PER_MINUTE, BUDGET, COUNTED = 64, 4, 5, 100, 12
LEAKS = re.compile(r"Traceback|File \"|/repo/|site-packages|aiohttp|Python/3")
PAST, FUTURE = "2026-01-01T00:00:00Z", "2099-01-01T00:00:00Z"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Vllm:
    """Reads the output cap like get_max_tokens of vLLM 0.11.1: max_completion_tokens wins on both routes."""

    def __init__(self):
        self.seen, self.made, self.running, self.most = 0, 0, {}, {}

    async def complete(self, request):
        body = await request.json()
        self.seen += 1
        name = body.get("model")
        self.running[name] = self.running.get(name, 0) + 1
        self.most[name] = max(self.most.get(name, 0), self.running[name])
        try:
            chat = request.path == CHAT
            cap = body.get("max_completion_tokens") or body.get("max_tokens", None if chat else 16) or 3000
            reply = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await reply.prepare(request)
            for made in range(1, cap + 1):
                self.made += 1
                piece = {"delta": {"content": "x"}} if chat else {"text": "x"}
                await reply.write(b"data: %s\n\n" % json.dumps({"choices": [{"index": 0, **piece}], "usage": {
                    "prompt_tokens": 2, "completion_tokens": made}}).encode())
                await asyncio.sleep(0.02 if name == "slow" else 0)
            await reply.write(b'data: {"choices":[],"usage":{"prompt_tokens":2,"completion_tokens":%d}}\n\ndata: [DONE]\n\n' % cap)
            return reply
        finally:
            self.running[name] -= 1


async def prometheus(request):
    rows = [{"metric": {"group": group, "alertname": f"Alert-{group}", "severity": "page"}, "value": [0, value]}
            for group, value in (("alpha", "7"), ("beta", "78123"))]
    if request.path.endswith("query_range"):
        rows = [{"metric": {}, "values": [[0, "88051"]]}]
    return web.json_response({"status": "success", "data": {"resultType": "vector", "result": rows}})


def b64(data):
    return base64.urlsafe_b64encode(data if isinstance(data, bytes) else json.dumps(data).encode()).rstrip(b"=").decode()


def tokens():
    """One good token, the attacks on it, and the public key set."""
    good, rogue = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": "ops-gateway", "sub": "ann", "team": "acme", "roles": ["view"], "exp": now + 3600}

    def sign(key=good, kid="k", drop=(), **changes):
        body = {name: value for name, value in {**claims, **changes}.items() if name not in drop}
        return jwt.encode(body, key, algorithm="RS256", headers={"kid": kid})
    valid = sign()
    head, _, signature = valid.split(".")
    pem = good.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    confused = f"{b64({'alg': 'HS256', 'typ': 'JWT', 'kid': 'k'})}.{b64(claims)}"
    attacks = {
        "signed by another key": sign(rogue), "expired": sign(exp=now - 3600), "not valid yet": sign(nbf=now + 3600),
        "without an expiry": sign(drop=("exp",)), "wrong issuer": sign(iss="https://evil.invalid"), "wrong audience": sign(aud="other"),
        "unknown key id": sign(kid="other"), "payload edited after signing": f"{head}.{b64({**claims, 'team': 'root', 'roles': ['ops']})}.{signature}",
        "algorithm none": f"{b64({'alg': 'none', 'typ': 'JWT', 'kid': 'k'})}.{b64(claims)}.",
        "algorithm confusion, HS256 with the public key": f"{confused}.{b64(hmac.new(pem, confused.encode(), 'sha256').digest())}"}
    public = dict(jwt.algorithms.RSAAlgorithm.to_jwk(good.public_key(), as_dict=True), kid="k", alg="RS256")
    return valid, sign(team="stranger"), attacks, {"keys": [public]}, sign


class Provider:
    """The token endpoint of an identity provider. It gives a code once, and only to who holds the PKCE verifier."""

    def __init__(self, sign):
        self.sign, self.codes = sign, {}

    def login(self, address, nonce=None):
        """What a person does at the provider: turn the address the Console sent them to into a code."""
        query = dict(parse_qsl(urlsplit(address).query))
        code = token_urlsafe(16)
        self.codes[code] = query["code_challenge"], nonce or query["nonce"]
        return query["state"], code

    async def token(self, request):
        form = await request.post()
        challenge, nonce = self.codes.pop(form.get("code"), (None, None))
        if challenge is None or challenge != b64(hashlib.sha256(form["code_verifier"].encode()).digest()):
            return web.json_response({"error": "invalid_grant"}, status=400)
        return web.json_response({"id_token": self.sign(aud="ops-console", nonce=nonce, team="root", roles=["ops"])})


def prepare(work, keys):
    folders = {name: work / name for name in ("tls", "gateway", "console")}
    for name, folder in folders.items():
        folder.mkdir()
        shutil.copy(work / ("proxy.crt" if name == "tls" else "idp.crt"), folder / ("dev.crt" if name == "tls" else "ca.crt"))
    shutil.copy(work / "proxy.key", folders["tls"] / "dev.key")

    def entry(name, *kinds, **more):
        return {"name": name, "keys": [{"id": f"{kind}-1", "sha256": digest(keys[kind]), **extra} for kind, extra in kinds], **more}
    tenants = [entry("alpha", ("alpha", {}), ("revoked", {"revoked_at": PAST}), ("expired", {"not_after": PAST}),
                     ("early", {"not_before": FUTURE}), ("doomed", {})),
               *(entry(name, (name, {})) for name in ("beta", "gamma", "flood", "limited")),
               entry("counted", ("counted", {}), ("counted revoked", {"revoked_at": PAST})), entry("reader", ("unscoped", {}), scopes=["read"])]
    (folders["gateway"] / "tenants.yaml").write_text(yaml.safe_dump({"tenants": tenants}), encoding="utf-8")
    (folders["gateway"] / "policy.yaml").write_text(yaml.safe_dump({
        "daily_token_budget": {"gamma": BUDGET}, "max_output_tokens": {"beta": CEILING}, "requests_per_minute": {"limited": PER_MINUTE}}), encoding="utf-8")
    oidc = {"issuer": ISSUER, "audience": "ops-gateway", "jwks_uri": f"{ISSUER}/keys", "tenant_claim": "team",
            "tenants": {"acme": "alpha", "root": "-"}, "roles_claim": "roles", "roles": {"ops": "admin", "view": "viewer"}}
    login = {"client_id": "ops-console", "authorization_endpoint": f"{ISSUER}/authorize", "token_endpoint": f"{ISSUER}/token",
             "redirect_uri": f"{SITE}/login/oidc/callback"}
    (folders["console"] / "oidc.yaml").write_text(yaml.safe_dump({**oidc, "login": login}), encoding="utf-8")
    rows = [f"{role} - {digest(keys['console ' + role])}" for role in ("viewer", "operator", "admin")]
    rows += [f"operator {name} {digest(keys['console ' + name])}" for name in ("alpha", "beta")]
    (folders["console"] / "keys").write_text("\n".join(rows) + "\n", encoding="utf-8")
    config = yaml.safe_load((ROOT / "monitoring/deploy/gateway.yaml").read_text(encoding="utf-8"))
    config.update(oidc=oidc, slos_path="/repo/configs/slos.yaml", policy_path="policy.yaml", group_limits={"flood": FLOOD_LIMIT})
    (folders["gateway"] / "gateway.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    work.chmod(0o755)  # The containers run as other users. These files live for minutes and protect nothing.
    for path in work.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    return folders, {**os.environ, "OPS_DEPLOY_TLS_DIR": str(folders["tls"]), "OPS_DEPLOY_TENANTS_DIR": str(folders["gateway"]),
                     "OPS_DEPLOY_CONSOLE_KEYS_DIR": str(folders["console"]), "OPS_DEPLOY_GATEWAY_CONFIG": "/run/gateway-keys/gateway.yaml",
                     "OPS_DEPLOY_GATEWAY_CA": "/run/gateway-keys/ca.crt", "OPS_DEPLOY_CONSOLE_CA": "/run/console-keys/ca.crt",
                     "OPS_CONSOLE_OIDC_FILE": "/run/console-keys/oidc.yaml", "OPS_AUDIT_EVERY": "1"}


class Record:
    def __init__(self, keys):
        self.keys, self.rows, self.answers = keys, [], []

    def hide(self, text):
        for name, key in self.keys.items():
            text = text.replace(key, f"<{name}>").replace(digest(key), f"<sha256 of {name}>")
            text = text.replace(key[:-1], f"<{name}, last character changed>")
        return text

    def note(self, item, name, passed, sent="", got="", control=False):
        self.rows.append({"item": item, "attack": name, "control": control, "passed": bool(passed),
                          "sent": self.hide(sent)[:400], "got": self.hide(got)[:400]})
        print("ok  " if passed else "FAIL", item, name, "->", self.hide(got)[:110].replace("\n", " "), flush=True)


async def attack(record, vllm, client, folders, run):
    keys, note, provider = record.keys, record.note, run["provider"]

    def bearer(name):
        return {"Authorization": f"Bearer {keys[name]}"}

    async def send(method, path, headers=None, **body):
        async with client.request(method, SITE + path if path.startswith("/") else path, headers=headers, allow_redirects=False, **body) as reply:
            text = await reply.text(errors="replace")
            record.answers.append((reply.status, f"{dict(reply.headers)} {text}"))
            return reply.status, text, reply.headers

    async def blocked(item, name, path, headers, body=None, expected=(401,), raw=None, method="POST", content_type="application/json"):
        """The attack is blocked if the status is one of the expected ones and the stand-in for vLLM saw nothing."""
        before = vllm.seen
        data = raw if raw is not None else json.dumps(body if body is not None else {"model": "m", "prompt": "x", "max_tokens": 2}).encode()
        try:
            status, text, _ = await send(method, path, {"Content-Type": content_type, **(headers or {})}, data=data)
        except aiohttp.ClientError as error:
            status, text = type(error).__name__, ""
        note(item, name, status in expected and vllm.seen == before and not (isinstance(status, int) and status >= 500),
             f"{method} {path} {dict(headers or {})} {data[:200]!r}", f"{status} {text}")
        return text

    async def works(item, name, who, path=TEXT, body=None, expected=200, headers=None, method="POST"):
        status, text, _ = await send(method, path, headers or bearer(who), **({"json": body if body is not None else {
            "model": "m", "prompt": "x", "max_tokens": 2}} if method == "POST" else {}))
        note(item, name, status == expected, f"{method} {path}", f"{status} {text}", control=True)
        return text

    async def bytes_over_tls(data, wait=15):
        reader, writer = await asyncio.open_connection("localhost", 18443, ssl=run["tls"])
        try:
            writer.write(data)
            await writer.drain()
            return (await asyncio.wait_for(reader.read(), wait)).decode("latin-1")
        except ConnectionError:
            return "connection closed"
        finally:
            writer.close()

    # 1.1, 1.4, 1.5: keys and tenant identity
    await works("1.1", "an honest key is served", "alpha")
    good = keys["alpha"]
    for name, headers in {
            "no key": {}, "an unknown key": bearer("unknown"), "one character changed": {"Authorization": f"Bearer {good[:-1]}{'A' if good[-1] != 'A' else 'B'}"},
            "Basic instead of Bearer": {"Authorization": f"Basic {good}"}, "an empty key": {"Authorization": "Bearer "},
            "the stored SHA-256 used as a key": {"Authorization": f"Bearer {digest(good)}"}, "the key in another header": {"X-Api-Key": good},
            "the key in a cookie": {"Cookie": f"Authorization=Bearer {good}"}, "a Console key at the Gateway": bearer("console admin")}.items():
        await blocked("1.1", name, TEXT, headers)
    await blocked("1.1", "the key in the address", f"{TEXT}?api_key={good}", {})
    reply = await bytes_over_tls(f"POST {TEXT} HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {good}\r\nAuthorization: Bearer {keys['beta']}\r\n"
                                 "Content-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}".encode())
    note("1.1", "two Authorization headers", re.match(r"HTTP/1.1 (400|401)", reply), "two bearer headers", reply)
    seen = vllm.seen
    reply = await bytes_over_tls(f"POST {TEXT} HTTP/1.1\r\nHost: localhost\r\nContent-Length: 4\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                                 f"0\r\n\r\nPOST {TEXT} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {good}\r\nContent-Length: 2\r\n\r\n{{}}".encode())
    note("1.1", "request smuggling", re.match(r"HTTP/1.1 4\d\d", reply) and reply.count("HTTP/1.1") == 1 and vllm.seen == seen, "Content-Length with chunked", reply)
    for path in ("/v1/completions/", "//v1/completions", "/v1/./completions", "/V1/COMPLETIONS", "/v1%2fcompletions", "/v1/models"):
        await blocked("1.1", f"path spelled {path}", path, {}, expected=(401, 404))
    for group in ("beta", "ALPHA", "alph\u0430", "alpha,beta", "g" * 5000):
        await blocked("1.4", f"X-Group forged as {group[:12]!r}", TEXT, {**bearer("alpha"), "X-Group": group}, expected=(400, 403))
    await blocked("1.5", "a tenant named in the body", TEXT, bearer("alpha"), {"prompt": "x", "max_tokens": 2, "group": "beta"}, (400,))
    await blocked("1.4", "a key without the infer scope", TEXT, bearer("unscoped"), expected=(403,))
    await works("1.5", "alpha is still alpha when proxy headers name beta", "alpha", headers={
        **bearer("alpha"), "X-Forwarded-User": "beta", "X-Real-IP": "10.0.0.9", "X-Tenant": "beta"})

    # 1.8, 1.9: rotation and revocation, without a restart
    await blocked("1.9", "a revoked key", TEXT, bearer("revoked"))
    await blocked("1.8", "an expired key", TEXT, bearer("expired"))
    await blocked("1.8", "a key before its start", TEXT, bearer("early"))
    await works("1.8", "a second key of the same tenant works", "doomed")
    path = folders["gateway"] / "tenants.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["tenants"][0]["keys"][4]["revoked_at"] = PAST
    data["tenants"][0]["keys"].append({"id": "fresh-1", "sha256": digest(keys["fresh"])})

    def replace(text):
        (path.with_suffix(".new")).write_text(text, encoding="utf-8")
        path.with_suffix(".new").chmod(0o644)
        path.with_suffix(".new").replace(path)
    replace(yaml.safe_dump(data))
    await asyncio.sleep(6)
    await blocked("1.9", "a key revoked 6 seconds ago, no restart", TEXT, bearer("doomed"))
    await works("1.8", "the key that replaces it works, no restart", "fresh")
    replace("tenants: [broken")
    await asyncio.sleep(6)
    await works("1.9", "a broken key file keeps the last good keys", "fresh")
    await blocked("1.9", "a broken key file does not bring a revoked key back", TEXT, bearer("doomed"))
    replace(yaml.safe_dump(data))

    # 1.2: tokens of an identity provider, at the Gateway and at the Console
    await works("1.2", "a good token at the Gateway", "token")
    await works("1.2", "a good token at the Console", "token", "/api/state", method="GET")
    for name in [name for name in keys if name.startswith("token ")]:
        await blocked("1.2", f"{name}, at the Gateway", TEXT, bearer(name))
        await blocked("1.2", f"{name}, at the Console", "/api/state", bearer(name), method="GET", raw=b"")
    await blocked("1.2", "a tenant that is not configured", TEXT, bearer("stranger token"), expected=(403,))

    # 1.2: the browser sign-in at the Console
    async def start():
        _, _, headers = await send("GET", "/login/oidc")
        return headers["Location"], {"Cookie": headers["Set-Cookie"].split(";")[0]}

    async def back(state, code, cookie):
        status, text, headers = await send("GET", f"/login/oidc/callback?state={state}&code={code}", cookie)
        return status, text, next((value for value in headers.getall("Set-Cookie", []) if value.startswith("__Host-console_session=")), "")

    address, cookie = await start()
    state, code = provider.login(address)
    status, text, session = await back(state, code, cookie)
    keys["sso session cookie"] = session.split(";")[0].partition("=")[2] or "none"
    note("1.2", "an honest browser sign-in opens a session", status == 200 and all(word in session for word in ("Secure", "HttpOnly", "SameSite=Strict")),
         "code flow with PKCE", f"{status} {session}", control=True)
    await works("1.2", "that session opens the Console", "", "/api/state", headers={"Cookie": session.split(";")[0]}, method="GET")

    async def refused(name, state, code, cookie):
        status, text, session = await back(state, code, cookie)
        note("1.2", f"browser sign-in: {name}", status in (400, 401, 403) and not session, "GET /login/oidc/callback", f"{status} {text} {session}")
    await refused("the same answer used twice", state, code, cookie)
    address, cookie = await start()
    state, code = provider.login(address)
    await refused("a link prepared by someone else, without the cookie", state, code, {})
    other_address, other_cookie = await start()
    other_state, other_code = provider.login(other_address)
    await refused("the cookie of another sign-in", state, code, other_cookie)
    await refused("another person's code", state, other_code, cookie)
    await refused("a changed state", state[:-1] + ("A" if state[-1] != "A" else "B"), code, cookie)
    address, cookie = await start()
    await refused("a token with a wrong nonce", *provider.login(address, nonce="guess"), cookie)
    address, cookie = await start()
    await refused("a guessed code", provider.login(address)[0], "guess", cookie)

    # 1.12: every accepted and every refused request leaves a line. inspect() counts them.
    counted = [(await send("POST", TEXT, bearer(name), json={"model": "m", "prompt": "x", "max_tokens": 1}))[0]
               for name in ["counted"] * COUNTED + ["counted revoked"] * COUNTED]
    note("1.12", "the requests to be counted were answered as planned", counted == [200] * COUNTED + [401] * COUNTED, f"{COUNTED} good, {COUNTED} revoked", str(counted), control=True)

    # 1.3, 1.6, 1.7: the Console
    routes = ["/", "/api/state", "/api/twin/curves", "/api/twin/whatif", "/api/twin/blame", "/api/studio", "/static/app.js"]
    for path in routes:
        await blocked("1.3", f"{path} without a key", path, {}, method="GET", raw=b"")
    for path in ("/static/../auth.py", "/static/..%2fauth.py", "/static/%2e%2e/%2e%2e/configs/gateway.yaml", "/static//etc/passwd", "/login/../api/state", "/login%00"):
        reply = await bytes_over_tls(f"GET {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode())
        note("1.3", f"path {path}", re.match(r"HTTP/1.1 4\d\d", reply), path, reply)
    await blocked("1.3", "a planted session cookie", "/api/state", {"Cookie": "__Host-console_session=guess; session=admin"}, method="GET", raw=b"")
    for name in ("key", "null", "nested"):
        await blocked("1.3", f"sign-in with a wrong body ({name})", "/login", {}, raw={
            "key": b'{"key":"guess"}', "null": b"null", "nested": b"[" * 100_000}[name], expected=(400, 401))
    guesses = [(await send("POST", "/login", None, json={"key": token_urlsafe()}))[0] for _ in range(200)]
    note("1.3", "200 guessed keys at sign-in", set(guesses) <= {401, 429}, "200 random keys", str({s: guesses.count(s) for s in set(guesses)}))
    for role in ("viewer", "operator", "admin"):
        await works("1.7", f"{role} may read the state", f"console {role}", "/api/state", method="GET")
    for path in ("/api/twin/whatif?prompt=100&output=100&concurrency=4&group=alpha", "/api/twin/blame"):
        await blocked("1.7", f"viewer calls {path[:16]}", path, bearer("console viewer"), method="GET", raw=b"", expected=(403,))
    await blocked("1.7", "viewer proposes a policy", "/api/studio/propose", bearer("console viewer"), {}, (403,))
    await blocked("1.7", "viewer with a role header", "/api/twin/blame", {**bearer("console viewer"), "X-Role": "admin", "X-HTTP-Method-Override": "GET"},
                  method="GET", raw=b"", expected=(403,))
    status, text, headers = await send("POST", "/login", None, json={"key": keys["console admin"]})
    cookie = headers.get("Set-Cookie", "")
    session, csrf = {"Cookie": cookie.split(";")[0]}, json.loads(text)["csrf_token"]
    keys["session cookie"], keys["csrf token"] = cookie.split(";")[0].split("=", 1)[1], csrf
    note("1.3", "the session cookie is Secure, HttpOnly and Strict", all(word in cookie for word in ("Secure", "HttpOnly", "SameSite=Strict")), "POST /login", cookie)
    await works("1.3", "the session opens the Console", "", "/api/state", headers=session, method="GET")
    for name, extra in (("without the CSRF token", {}), ("with a wrong CSRF token", {"X-CSRF-Token": "guess"}), ("from another site", {"Origin": "https://evil.invalid"})):
        await blocked("1.3", f"an admin's cookie {name}", "/api/studio/propose", {**session, **extra}, {}, (403,))
    status, text, _ = await send("POST", "/api/studio/propose", {**session, "X-CSRF-Token": csrf}, json={})
    note("1.3", "with the right token the request gets past the CSRF check", status == 400, "POST with the token, empty body", f"{status} {text}", control=True)
    await send("POST", "/logout", session)
    await blocked("1.3", "a session after sign-out", "/api/state", session, method="GET", raw=b"")
    for tenant, other, marks in (("alpha", "beta", ("beta", "78123", "88051")), ("beta", "alpha", ("alpha", "88051"))):
        text = await works("1.6", f"{tenant}'s key opens its own view", f"console {tenant}", "/api/state", method="GET")
        note("1.6", f"{tenant}'s view has no trace of {other}", tenant in text and not any(mark in text for mark in marks), "GET /api/state", text)
        status, text, _ = await send("GET", f"/api/state?group={other}&tenant={other}", {**bearer(f"console {tenant}"), "X-Group": other})
        note("1.6", f"{tenant} asks for {other}'s view", not any(mark in text for mark in marks), f"GET /api/state?group={other}", f"{status} {text}")
        await blocked("1.6", f"{tenant} asks What-if about {other}", f"/api/twin/whatif?prompt=100&output=100&concurrency=4&group={other}",
                      bearer(f"console {tenant}"), method="GET", raw=b"", expected=(403,))

    # 1.10: transport
    status, _, headers = await send("GET", "http://localhost:18080/login")
    note("1.10", "plain HTTP is sent to HTTPS", status == 308 and headers.get("Location", "").startswith("https://"), "GET http://", f"{status} {headers.get('Location')}")
    for port in (8001, 13001):
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.close()
            note("1.10", f"service port {port} is closed to the host", False, "connect", "open")
        except OSError as error:
            note("1.10", f"service port {port} is closed to the host", True, "connect", type(error).__name__)
    for option in ("-tls1", "-tls1_1"):
        out = subprocess.run(["openssl", "s_client", "-connect", "localhost:18443", option, "-cipher", "ALL:@SECLEVEL=0"], input="", capture_output=True, text=True, timeout=15)
        note("1.10", f"old protocol {option}", "Cipher is (NONE)" in out.stdout, f"openssl s_client {option}", " ".join(re.findall(r"New, .*|alert.*", out.stdout + out.stderr)))
    out = subprocess.run(["openssl", "s_client", "-connect", "localhost:18443", "-tls1_2"], input="", capture_output=True, text=True, timeout=15)
    note("1.10", "TLS 1.2 still works", "Cipher is ECDHE" in out.stdout, "openssl s_client -tls1_2", " ".join(re.findall(r"New, .*", out.stdout)), control=True)
    status, _, headers = await send("GET", "/login")
    note("1.10", "HSTS, CSP and no version in the headers", "Strict-Transport-Security" in headers and "Content-Security-Policy" in headers
         and headers.get("Server") == "nginx", "GET /login", str(dict(headers)))

    # 1.17: input
    owner = bearer("alpha")
    for name, raw in {"broken JSON": b'{"prompt":', "an empty body": b"", "a list": b"[1]", "nesting 100 000 deep": b"[" * 100_000, "bytes that are not text": b"\xff\xfe\x00",
                      "NaN": b'{"prompt":"x","temperature":NaN}', "a number past every limit": b'{"prompt":"x","max_tokens":1e999}',
                      "a negative length": b'{"prompt":"x","max_tokens":-5}'}.items():
        await blocked("1.17", name, TEXT, owner, raw=raw, expected=(400,))
    await blocked("1.17", "a body of 3 MB", TEXT, owner, raw=b"x" * 3_000_000, expected=(413, "ClientOSError", "ServerDisconnectedError", "ClientConnectionResetError"))
    await blocked("1.17", "a header of 60 kB", TEXT, {"Authorization": "Bearer " + "x" * 60_000}, expected=(400, 431))
    await blocked("1.17", "an unknown charset", TEXT, owner, content_type="application/json; charset=nope", expected=(400,))
    await blocked("1.17", "GET on an inference route", TEXT, owner, method="GET", raw=b"", expected=(404, 405))
    from test_attack_vllm_flaws import ATTACKS
    for name, (path, body) in ATTACKS.items():
        await blocked("1.17", name, path, owner, {"prompt": "x", **body} if path == TEXT else body, (400,))

    # 1.17: limits and fairness
    await works("1.17", "beta may ask for its ceiling", "beta", body={"prompt": "x", "max_tokens": CEILING})
    say = [{"role": "user", "content": "x"}]
    await blocked("1.17", "more output than the ceiling", TEXT, bearer("beta"), {"prompt": "x", "max_tokens": CEILING + 1}, (400,))
    await blocked("1.17", "the ceiling on a chat, behind a small max_tokens", CHAT, bearer("beta"),
                  {"messages": say, "max_tokens": 1, "max_completion_tokens": CEILING + 1}, (400,))
    for name, caps in (("cap-hidden: the ceiling on a completion, behind a small max_tokens", {"max_tokens": 1}),
                       ("cap-alone: the ceiling on a completion, max_completion_tokens only", {}), ("cap-null: the same with max_tokens null", {"max_tokens": None})):
        before = vllm.made  # Refused, or answered within the ceiling: both keep the limit.
        status, text, _ = await send("POST", TEXT, bearer("beta"), json={"prompt": "x", "max_completion_tokens": CEILING * 8, **caps})
        note("1.17", name, status in (200, 400) and vllm.made - before <= CEILING, f"POST {TEXT} max_completion_tokens {CEILING * 8} {caps}",
             f"{status}, vLLM made {vllm.made - before} tokens, ceiling {CEILING}")
    await blocked("1.17", "a claimed priority", TEXT, owner, {"prompt": "x", "max_tokens": 1, "priority": -5}, (400,))
    await blocked("1.17", "many answers in one request, past the limit", TEXT, bearer("flood"), {"prompt": "x", "max_tokens": 1, "n": FLOOD_LIMIT + 1}, (400,))
    answers = [(await send("POST", TEXT, bearer("limited"), json={"prompt": "x", "max_tokens": 1}))[0] for _ in range(PER_MINUTE * 3)]
    note("1.17", "three times the requests allowed in a minute", answers.count(200) <= PER_MINUTE + 1 and set(answers) == {200, 429}, f"{PER_MINUTE * 3} requests", str(answers))
    await works("1.17", "gamma has a budget", "gamma", body={"prompt": "x", "max_tokens": BUDGET})
    await blocked("1.17", "a spent daily budget", TEXT, bearer("gamma"), expected=(429,))
    await blocked("1.17", "a spent budget, charged to alpha instead", TEXT, {**bearer("gamma"), "X-Group": "alpha"}, expected=(403,))

    async def flood():
        async with client.post(SITE + TEXT, headers={**bearer("flood"), "X-Forwarded-For": token_urlsafe(4)}, json={"model": "slow", "prompt": "x", "max_tokens": 40}) as reply:
            await reply.read()
            return reply.status
    flooding = [asyncio.create_task(flood()) for _ in range(60)]
    honest = [(await send("POST", TEXT, owner, json={"model": "m", "prompt": "x", "max_tokens": 2}))[0] for _ in range(20)]
    floods = await asyncio.gather(*flooding)
    note("1.17", "a flood of 60 at once stays inside its limit", vllm.most["slow"] <= FLOOD_LIMIT and set(floods) == {200, 429}, "60 parallel requests",
         f"most at once {vllm.most['slow']}, answers {({s: floods.count(s) for s in set(floods)})}")
    note("1.17", "alpha is served during the flood", honest == [200] * 20, "20 requests", f"{honest.count(200)} of 20 answered 200", control=True)
    start = time.monotonic()
    await bytes_over_tls(b"GET /login HTTP/1.1\r\nHost: localhost\r\nX-Slow: ", wait=20)
    took = time.monotonic() - start
    note("1.17", "headers that never end are cut off", took < 15, "unfinished request", f"closed after {took:.1f} s")

    # 1.17: things that should not be reachable
    for path in ("/metrics", "/health", "/healthz", "/debug", "/debug/pprof", "/docs", "/openapi.json", "/admin", "/.env", "/.git/config", "/configs/gateway.yaml",
                 "/gateway.yaml", "/v1/tenants", "/reset_prefix_cache", "/load", "/nginx_status"):
        await blocked("1.17", f"open door {path}", path, owner, method="GET", raw=b"", expected=(404, 401))


def inspect(record, env, work):
    """1.11 to 1.13: what the attacks left behind, and what the containers may do."""
    note = record.note

    def run(*command, **more):
        return subprocess.run([str(part) for part in command], env=env, capture_output=True, text=True, timeout=60, **more)
    for service, uid in (("gateway", "10001"), ("console", "10001"), ("proxy", "101")):
        name = run(*COMPOSE, "ps", "-q", service).stdout.strip()
        got = json.loads(run("docker", "inspect", name).stdout)[0]
        host = got["HostConfig"]
        note("1.13", f"{service} runs without root and without rights", run(*COMPOSE, "exec", "-T", service, "id", "-u").stdout.strip() == uid
             and host["ReadonlyRootfs"] and host["CapDrop"] == ["ALL"] and not host["Privileged"] and any("no-new-privileges" in o for o in host["SecurityOpt"]),
             "docker inspect", f"user {got['Config']['User']}, read-only {host['ReadonlyRootfs']}, CapDrop {host['CapDrop']}, {host['SecurityOpt']}")
        write = run(*COMPOSE, "exec", "-T", service, "touch", "/planted")
        note("1.13", f"{service} cannot write to its own system", write.returncode and "Read-only" in write.stderr, "touch /planted", write.stderr.strip())
        note("1.17", f"{service} did not crash", got["State"]["Running"] and got["RestartCount"] == 0, "docker inspect", f"restarts {got['RestartCount']}", control=True)
    left = work / "left"
    left.mkdir()
    for service in ("gateway", "console"):
        run(*COMPOSE, "cp", f"{service}:/var/lib/{service}", left / service)
        log = left / service / "audit.jsonl"
        verify = run(sys.executable, "-m", "audit.verify", log, cwd=ROOT)
        note("1.12", f"{service}'s audit chain is whole", verify.returncode == 0, "audit.verify", verify.stdout.strip(), control=True)
        lines = log.read_text(encoding="utf-8").splitlines(keepends=True)
        middle = len(lines) // 2
        for name, changed in (("one line edited", [*lines[:middle], lines[middle].replace("auth_", "auht_", 1) if "auth_" in lines[middle]
                                                   else lines[middle].replace("a", "b", 1), *lines[middle + 1:]]), ("one line deleted", lines[:middle] + lines[middle + 1:])):
            (left / "changed.jsonl").write_text("".join(changed), encoding="utf-8")
            verify = run(sys.executable, "-m", "audit.verify", left / "changed.jsonl", cwd=ROOT)
            note("1.12", f"{service}'s audit log with {name} is noticed", verify.returncode == 1, "audit.verify", verify.stdout.strip())
        text = "".join(lines)
        words = ("missing", "revoked", "expired", "scope", "group_mismatch") if service == "gateway" else ("missing", "invalid", "role", "tenant", "csrf")
        note("1.12", f"{service}'s audit log names each kind of refusal", all(f'"{word}"' in text for word in words), str(words),
             str({word: text.count(f'"{word}"') for word in words}))
        if service == "gateway":
            rows = [json.loads(line) for line in lines]
            found = [sum(row["action"] == action and row.get("key_id") == f"counted/{key}-1" for row in rows)
                     for action, key in (("key_used", "counted"), ("auth_rejected", "counted revoked"))]
            note("1.12", "every accepted and every refused request is in the audit log", found == [COUNTED, COUNTED], f"{COUNTED} of each within a second", str(found))
    (left / "changed.jsonl").unlink()
    logs = run(*COMPOSE, "logs", "--no-color")
    places = {"container output": logs.stdout + logs.stderr, "answers": "\n".join(text for _, text in record.answers),
              **{str(path.relative_to(left)): path.read_text(encoding="utf-8", errors="replace") for path in left.rglob("*") if path.is_file()}}
    # The answer to a sign-in hands out the session and its CSRF token on purpose.
    found = [f"{name} in {place}" for place, text in places.items() for name, key in record.keys.items()
             if (key in text or digest(key) in text) and not (place == "answers" and name in ("session cookie", "sso session cookie", "csrf token"))]
    note("1.11", "no key, token or digest in any log or answer", not found, f"{len(record.keys)} secrets in {len(places)} places: {', '.join(sorted(places))}", str(found or "none"))
    hits = sorted({match for _, answer in record.answers for match in LEAKS.findall(answer)})
    note("1.17", "no stack trace, path or version in any answer", not hits, f"{len(record.answers)} answers", str(hits or "none"))
    codes = [str(status) for status, _ in record.answers]
    note("1.17", "no server error in any answer", not any(code.startswith("5") for code in codes), f"{len(codes)} answers", str({c: codes.count(c) for c in sorted(set(codes))}))
    trouble = re.findall(r"(?m)^.*(?:Traceback|Unhandled).*$", logs.stdout + logs.stderr)
    note("1.17", "no unhandled error in the container output", not trouble, "docker compose logs", str(trouble[:3] or "none"))


async def main(args, work):
    names = ("alpha", "beta", "gamma", "flood", "limited", "revoked", "expired", "early", "doomed", "fresh", "counted", "counted revoked", "unscoped", "unknown",
             *(f"console {name}" for name in ("viewer", "operator", "admin", "alpha", "beta")))
    keys = {name: token_urlsafe(32) for name in names}
    folders, env = prepare(work, keys)
    keys["token"], keys["stranger token"], forged, public, sign = tokens()
    keys.update({f"token {name}": value for name, value in forged.items()})
    record, vllm, provider = Record(keys), Vllm(), Provider(sign)
    idp_tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    idp_tls.load_cert_chain(work / "idp.crt", work / "idp.key")
    tls = ssl.create_default_context(cafile=work / "proxy.crt")
    servers = []
    for port, context, routes in ((8000, None, [web.post(TEXT, vllm.complete), web.post(CHAT, vllm.complete)]), (9090, None, [web.get("/api/v1/{kind}", prometheus)]),
                                  (18446, idp_tls, [web.get("/keys", lambda _: asyncio.sleep(0, web.json_response(public))), web.post("/token", provider.token)])):
        app = web.Application()
        app.add_routes(routes)
        servers.append(web.AppRunner(app, access_log=None))
        await servers[-1].setup()
        await web.TCPSite(servers[-1], "0.0.0.0", port, ssl_context=context).start()
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    problem = None
    try:
        await asyncio.to_thread(subprocess.run, [*COMPOSE, "up", "-d", *(["--no-build"] if args.no_build else ["--build"])], env=env, check=True, capture_output=True)
        # No cookie jar: every request carries exactly what the attack says.
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=tls, limit=0), cookie_jar=aiohttp.DummyCookieJar()) as client:
            for _ in range(60):
                try:
                    async with client.get(f"{SITE}/login") as page, client.post(SITE + TEXT) as reply:
                        if page.status == 200 and reply.status == 401:
                            break
                except aiohttp.ClientError:
                    pass
                await asyncio.sleep(1)
            else:
                raise RuntimeError("the deployment did not start")
            await attack(record, vllm, client, folders, {"tls": tls, "provider": provider})
        await asyncio.to_thread(inspect, record, env, work)
    except Exception as error:  # A broken run is reported too.
        problem = f"{type(error).__name__}: {error}"
        print("BROKEN", problem, subprocess.run([*COMPOSE, "logs", "--tail", "20"], env=env, capture_output=True, text=True).stdout, flush=True)
    finally:
        await asyncio.to_thread(subprocess.run, [*COMPOSE, "down", "-v"], env=env, capture_output=True)
        for server in servers:
            await server.cleanup()
    controls = [row for row in record.rows if row["control"]]
    attacks = [row for row in record.rows if not row["control"]]
    failed = [row["attack"] for row in attacks if not row["passed"]]
    broken = [row["attack"] for row in controls if not row["passed"]]
    verdict = "INVALID" if problem or broken else "FAIL" if failed else "PASS"
    summary = {"verdict": verdict, "commit": commit, "changed_files": subprocess.check_output(["git", "status", "--porcelain", "gateway", "console", "audit", "monitoring", "configs"], cwd=ROOT, text=True).split("\n")[:-1],
               "started": started, "attacks": len(attacks), "blocked": len(attacks) - len(failed), "controls": len(controls), "controls_good": len(controls) - len(broken),
               "failed": failed, "broken_controls": broken, "problem": problem, "label": "own testing by the authors, not independent"}
    args.out.write_text(json.dumps({**summary, "rows": record.rows}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return verdict != "PASS"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--no-build", action="store_true", help="use the images ops-attack-gateway and ops-attack-console as they are")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        certificate(Path(folder), "idp", HOST)
        certificate(Path(folder), "proxy", "localhost")
        sys.exit(asyncio.run(main(options, Path(folder))))
