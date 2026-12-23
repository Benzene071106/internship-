import asyncio
import base64
from contextlib import asynccontextmanager
from hashlib import sha256
import json
from secrets import token_urlsafe
from time import time
from urllib.parse import parse_qsl, urlsplit

import aiohttp
from aiohttp import web
from cryptography.hazmat.primitives.asymmetric import rsa
import pytest
import yaml

from console import auth, server as console, sso
from test_gateway import serve
from test_oidc import jwk, make, settings

SESSION, STATE = "__Host-console_session", "__Host-console_sso"
CLIENT = "ops-console"


@pytest.fixture(scope="module")
def private():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class Provider:
    """An OIDC provider that checks the PKCE verifier, the redirect URI and single use of the code."""

    def __init__(self, private):
        self.private, self.codes, self.exchanges = private, {}, []
        self.claims, self.nonce, self.reply, self.secret = {}, None, None, None

    def app(self):
        async def authorize(request):
            query = dict(request.query)
            assert query["response_type"] == "code" and query["code_challenge_method"] == "S256" and "openid" in query["scope"].split()
            code = token_urlsafe(16)
            self.codes[code] = query
            raise web.HTTPFound(f"{query['redirect_uri']}?code={code}&state={query['state']}")

        async def token(request):
            form = dict(await request.post())
            self.exchanges.append((form, request.headers.get("Authorization")))
            if self.reply:
                return self.reply()
            query = self.codes.pop(form["code"], None)
            challenge = base64.urlsafe_b64encode(sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            if self.secret:
                pair = base64.b64encode(f"{CLIENT}:{self.secret}".encode()).decode()
                known = request.headers.get("Authorization") == f"Basic {pair}" and "client_id" not in form
            else:
                known = form.get("client_id") == CLIENT
            if not query or not known or challenge != query["code_challenge"] or form["redirect_uri"] != query["redirect_uri"]:
                return web.json_response({"error": "invalid_grant"}, status=400)
            claims = {"aud": CLIENT, "nonce": self.nonce or query["nonce"], "team": "root", **self.claims}
            return web.json_response({"id_token": make(self.private, claims), "token_type": "Bearer"})

        async def keys(_):
            return web.json_response({"keys": [jwk(self.private, "k1")]})
        app = web.Application()
        app.router.add_get("/authorize", authorize)
        app.router.add_post("/token", token)
        app.router.add_get("/jwks", keys)
        return app


@pytest.fixture
def setup(tmp_path, monkeypatch, private):
    monkeypatch.delenv("OPS_CONSOLE_KEYS_FILE", raising=False)
    monkeypatch.setenv("OPS_AUDIT_LOG", str(tmp_path / "audit"))

    @asynccontextmanager
    async def start(**login):
        provider = Provider(private)
        # The Console has to know its own address for redirect_uri, so reserve one first.
        runner = web.AppRunner(web.Application())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        await runner.cleanup()
        url = f"http://127.0.0.1:{port}"
        async with serve(provider.app()) as idp:
            data = settings(jwks_uri=idp + "/jwks", login={
                "client_id": CLIENT, "authorization_endpoint": idp + "/authorize", "token_endpoint": idp + "/token",
                "redirect_uri": url + sso.CALLBACK, **login})
            (tmp_path / "oidc.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
            monkeypatch.setenv("OPS_CONSOLE_OIDC_FILE", str(tmp_path / "oidc.yaml"))
            runner = web.AppRunner(console.create_app(), access_log=None)
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", port).start()
            try:
                async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as client:
                    yield Browser(client, url), provider
            finally:
                await runner.cleanup()
    return start


class Browser:
    def __init__(self, client, url):
        self.client, self.url, self.cookies = client, url, {}

    async def get(self, url, method="GET"):
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())} if self.cookies else {}
        async with self.client.request(method, url if "://" in url else self.url + url, headers=headers, allow_redirects=False) as reply:
            for name, cookie in reply.cookies.items():
                if cookie["max-age"] == "0":
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = cookie.value
            return reply, await reply.text()

    async def to_callback(self):
        """Start a sign-in, visit the provider and return the callback address it sends the browser to."""
        reply, _ = await self.get("/login/oidc")
        assert reply.status == 302
        cookie = reply.cookies[STATE]
        assert cookie["samesite"] == "Lax" and cookie["httponly"] and cookie["secure"] and cookie["path"] == "/"
        async with self.client.get(reply.headers["Location"], allow_redirects=False) as answer:
            return answer.headers["Location"]


def test_sign_in_use_and_sign_out(setup, tmp_path):
    async def run():
        async with setup() as (browser, provider):
            assert "Sign in with your organisation" in (await browser.get("/login"))[1]
            assert (await browser.get("/"))[0].status == 401
            reply, page = await browser.get(await browser.to_callback())
            assert reply.status == 200 and 'content="0;url=/"' in page
            cookie = reply.cookies[SESSION]
            assert cookie["samesite"] == "Strict" and cookie["httponly"] and cookie["secure"]
            assert 500 < int(cookie["max-age"]) <= 600  # The token's remaining life, not the usual hour.
            assert set(browser.cookies) == {SESSION}
            assert (await browser.get("/"))[0].status == 200
            assert (await browser.get("/api/state", "POST"))[0].status == 403  # An operator, and no CSRF token.
            old = dict(browser.cookies)
            assert (await browser.get("/logout", "POST"))[0].status == 204
            browser.cookies = old
            assert (await browser.get("/"))[0].status == 401
            form, authorization = provider.exchanges[0]
            assert form["client_id"] == CLIENT and authorization is None
    asyncio.run(run())
    events = [json.loads(line) for line in (tmp_path / "audit").read_text(encoding="utf-8").splitlines()]
    assert ("operator", "sign_in", "ok") in {(e["actor"], e["action"], e["outcome"]) for e in events}


def test_client_secret_goes_in_the_header_only(setup, monkeypatch):
    monkeypatch.setenv("OPS_CONSOLE_OIDC_CLIENT_SECRET", "s3cret")

    async def run():
        async with setup() as (browser, provider):
            provider.secret = "s3cret"
            assert (await browser.get(await browser.to_callback()))[0].status == 200
            assert "s3cret" not in str(provider.exchanges[0][0])
    asyncio.run(run())


@pytest.mark.parametrize("claims,status", [
    ({"team": "acme"}, 200), ({"team": "stranger"}, 403), ({"team": None}, 403), ({"roles": []}, 403),
    ({"aud": "ops-gateway"}, 401), ({"aud": [CLIENT, "other"]}, 401), ({"aud": [CLIENT, "other"], "azp": "other"}, 401),
    ({"aud": [CLIENT, "other"], "azp": CLIENT}, 200), ({"iss": "https://evil.example"}, 401), ({"exp": int(time()) - 3600}, 401),
])
def test_claims_decide_access(setup, claims, status):
    """Escalation: a token for another client, issuer, tenant or role, or an old one."""
    async def run():
        async with setup() as (browser, provider):
            provider.claims = claims
            reply, page = await browser.get(await browser.to_callback())
            assert reply.status == status and (SESSION in browser.cookies) == (status == 200)
            if status != 200:
                assert "Back to sign-in" in page and STATE not in browser.cookies
    asyncio.run(run())


def test_forged_replayed_and_borrowed_answers(setup, monkeypatch):
    """Login CSRF and code injection: change the state, drop the cookie, reuse an answer, or send a victim the attacker's."""
    async def run():
        async with setup() as (browser, provider):
            async def refused(url, cookies=None):
                before = len(provider.exchanges)
                if cookies is not None:
                    browser.cookies = cookies
                reply, _ = await browser.get(url)
                assert reply.status == 401 and SESSION not in browser.cookies
                return len(provider.exchanges) - before

            callback = await browser.to_callback()
            state = browser.cookies[STATE]
            query = dict(parse_qsl(urlsplit(callback).query))
            base = callback.split("?")[0]
            for url in (base, f"{base}?code=x", f"{base}?state={state}", f"{base}?code={query['code']}&state=forged",
                        f"{base}?error=access_denied&state={state}", f"{base}?code=x&state=%C3%A9"):
                assert await refused(url, {STATE: state}) == 0, url
            assert await refused(callback, {}) == 0  # The victim's browser never started this sign-in.
            victim = await browser.to_callback()
            victim_cookie = dict(browser.cookies)
            assert await refused(callback, victim_cookie) == 0  # The attacker's answer in the victim's browser.
            browser.cookies = {STATE: state}
            assert (await browser.get(callback))[0].status == 200  # The rightful browser, once.
            assert await refused(callback, {STATE: state}) == 0
            swapped = f"{base}?code={dict(parse_qsl(urlsplit(victim).query))['code']}&state="
            other = await browser.to_callback()
            stolen = swapped + dict(parse_qsl(urlsplit(other).query))["state"]
            assert await refused(stolen) == 1  # A stolen code fails at the provider: it belongs to another verifier.

            clock = sso.monotonic
            late = await browser.to_callback()
            with monkeypatch.context() as patch:
                patch.setattr(sso, "monotonic", lambda: clock() + sso.PENDING_SECONDS + 1)
                assert await refused(late) == 0
            provider.nonce = "someone-elses"
            assert await refused(await browser.to_callback()) == 1
    asyncio.run(run())



@pytest.mark.parametrize("reply", [
    lambda: web.Response(status=500), lambda: web.Response(text="not json"), lambda: web.json_response([]),
    lambda: web.json_response({"access_token": "x"}), lambda: web.json_response({"id_token": 5}), lambda: web.json_response({"id_token": "a.b.c"}),
    lambda: web.Response(status=302, headers={"Location": "/elsewhere"}), lambda: web.Response(body=b"[" * 100_000),
    lambda: web.Response(body=b" " * (sso.MAX_REPLY_BYTES + 1)),
])
def test_bad_answers_from_the_token_endpoint(setup, reply):
    async def run():
        async with setup() as (browser, provider):
            provider.reply = reply
            assert (await browser.get(await browser.to_callback()))[0].status == 401
    asyncio.run(run())


def test_remembered_sign_ins_are_bounded(setup, monkeypatch):
    """Abuse: finished sign-ins are remembered to refuse a replay, but not without end."""
    monkeypatch.setattr(sso, "MAX_USED", 2)
    flow = []
    monkeypatch.setattr(auth, "Sso", lambda *args: flow.append(sso.Sso(*args)) or flow[0])

    async def run():
        async with setup() as (browser, _):
            for _ in range(4):
                assert (await browser.get(await browser.to_callback()))[0].status == 200
            assert len(flow[0].used) == 2
    asyncio.run(run())


def test_a_key_file_reload_keeps_sso_sessions(setup, tmp_path, monkeypatch):
    keys = tmp_path / "keys"
    keys.write_text(f"viewer - {'0' * 64}\n", encoding="utf-8")
    monkeypatch.setattr(console, "AUTH_RELOAD_SECONDS", 0.02)

    async def run():
        monkeypatch.setenv("OPS_CONSOLE_KEYS_FILE", str(keys))
        async with setup() as (browser, _):
            await browser.get(await browser.to_callback())
            keys.write_text(f"viewer - {'1' * 64}\noperator - {'2' * 64}\n", encoding="utf-8")
            async with asyncio.timeout(4):
                while "key_reload" not in ((tmp_path / "audit").read_text(encoding="utf-8")):
                    await asyncio.sleep(0.02)
            assert (await browser.get("/"))[0].status == 200
    asyncio.run(run())


@pytest.mark.parametrize("change", [
    {"client_id": ""}, {"client_id": None}, {"extra": 1}, {"scopes": ["profile"]}, {"scopes": "openid"},
    {"token_endpoint": "http://idp.example/token"}, {"authorization_endpoint": "javascript:alert(1)"},
    {"redirect_uri": "https://console.example/elsewhere"}, {"redirect_uri": "http://console.example/login/oidc/callback"},
])
def test_configuration_is_validated(setup, change):
    async def run():
        with pytest.raises(ValueError, match="oidc.login"):
            async with setup(**change):
                pass
    asyncio.run(run())


def test_without_login_settings_there_is_no_sso_route(tmp_path, monkeypatch):
    (tmp_path / "oidc.yaml").write_text(yaml.safe_dump(settings()), encoding="utf-8")
    monkeypatch.setenv("OPS_CONSOLE_OIDC_FILE", str(tmp_path / "oidc.yaml"))
    app = console.create_app()
    assert not any("oidc" in route.resource.canonical for route in app.router.routes())
