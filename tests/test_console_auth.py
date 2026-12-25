import asyncio
import base64
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from secrets import token_urlsafe
import subprocess
import sys

import aiohttp
from aiohttp import web
from prometheus_client.parser import text_string_to_metric_families
import pytest

import console.auth as console_auth
import console.server as console
from tests.test_gateway import serve


ROUTES = {
    ("GET", "/"): "/",
    ("GET", "/api/state"): "/api/state",
    ("GET", "/api/twin/curves"): "/api/twin/curves",
    ("GET", "/api/twin/whatif"): "/api/twin/whatif",
    ("GET", "/api/twin/blame"): "/api/twin/blame",
    ("GET", "/static"): "/static/index.html",
}
ROUTES.update({("HEAD", path): url for (_, path), url in list(ROUTES.items())})
ROUTES.update({(method, f"/api/studio{path}"): f"/api/studio{path}" for method, path in
               (("GET", ""), ("GET", "/compare"), ("POST", "/propose"), ("POST", "/decide"))})
ROUTES.update({("GET", "/healthz"): "/healthz", ("GET", "/login"): "/login", ("POST", "/login"): "/login",
               ("POST", "/logout"): "/logout"})


def authorization(key):
    return {"Authorization": f"Bearer {key}"}


def key_line(role, tenant, key):
    return f"{role} {tenant} {sha256(key.encode()).hexdigest()}\n"


@pytest.fixture
def config(tmp_path, monkeypatch):
    keys = {role: token_urlsafe() for role in ("viewer", "operator", "admin", "tenant", "other")}
    path = tmp_path / "keys"
    path.write_text("".join(key_line(role, "-", keys[role]) for role in ("viewer", "operator", "admin"))
                    + key_line("operator", "alpha", keys["tenant"])
                    + key_line("operator", "beta", keys["other"]), encoding="utf-8")
    monkeypatch.setenv("OPS_CONSOLE_KEYS_FILE", str(path))
    return keys, path


def test_router_authentication_coverage(config):
    async def run():
        app = console.create_app()
        routes = {(r.method, r.resource.canonical) for r in app.router.routes()}
        assert routes == ROUTES.keys()
        async with serve(app) as url, aiohttp.ClientSession() as client:
            for (method, path), target in ROUTES.items():
                async with client.request(method, url + target) as reply:
                    if method == "GET" and path in {"/healthz", "/login"}:
                        assert reply.status == 200
                    elif path == "/logout":
                        assert reply.status == 204
                    else:
                        assert reply.status == 401
                        assert reply.headers["WWW-Authenticate"] == "Bearer"
    asyncio.run(run())


def test_roles_cookie_and_csrf(config, monkeypatch):
    keys, _ = config
    monkeypatch.setattr(console, "whatif", lambda *args: {"verdict": "UNKNOWN"})
    monkeypatch.setattr(console, "blame_example", lambda: {"source": "synthetic"})
    async def run():
        app = console.create_app()
        async def mutate(request):
            return web.json_response({"ok": True})
        app.router.add_post("/future", mutate)
        async with serve(app) as url, aiohttp.ClientSession() as client:
            for role in ("viewer", "operator", "admin"):
                headers = authorization(keys[role])
                for path in ("/", "/static/index.html"):
                    async with client.get(url + path, headers=headers) as reply:
                        assert reply.status == 200
                for path in ("/api/twin/whatif?prompt=1&output=2&concurrency=3", "/api/twin/blame"):
                    async with client.get(url + path, headers=headers) as reply:
                        assert reply.status == (403 if role == "viewer" else 200)
                async with client.post(url + "/future", headers=headers) as reply:
                    assert reply.status == (200 if role == "admin" else 403)
            async with client.head(url + "/", headers=authorization(keys["viewer"])) as reply:
                assert reply.status == 403
            async with client.post(url + "/login", json={"key": "wrong"}) as reply:
                assert reply.status == 401 and reply.headers["WWW-Authenticate"] == "Bearer"
            async with client.post(url + "/login", json={"key": keys["admin"]}) as reply:
                assert reply.status == 200
                session = reply.cookies["__Host-console_session"]
                assert session["secure"] and session["httponly"] and session["samesite"] == "Strict"
                assert session["path"] == "/" and not session["domain"]
                csrf = (await reply.json())["csrf_token"]
                assert keys["admin"] not in str(reply.headers)
            cookie = {"__Host-console_session": session.value}
            async with client.get(url + "/", cookies=cookie) as reply:
                assert reply.status == 200
            async with client.get(url + "/", cookies=cookie, headers=authorization("wrong")) as reply:
                assert reply.status == 401
            for headers, status in [({}, 403), ({"X-CSRF-Token": "wrong"}, 403),
                                    ({"X-CSRF-Token": csrf}, 200)]:
                async with client.post(url + "/future", cookies=cookie, headers=headers) as reply:
                    assert reply.status == status
    asyncio.run(run())


def test_sign_out_ends_only_that_session(config):
    keys, _ = config

    async def run():
        async with serve(console.create_app()) as url, aiohttp.ClientSession() as client:
            async def session(role):
                async with client.post(url + "/login", json={"key": keys[role]}) as reply:
                    return {"Cookie": f"__Host-console_session={reply.cookies['__Host-console_session'].value}"}

            async def status(headers):
                async with client.get(url + "/", headers=headers) as reply:
                    return reply.status
            viewer, other = await session("viewer"), await session("viewer")
            assert (await status(viewer), await status(other)) == (200, 200)
            for headers in (viewer, viewer, {}, {"Cookie": "__Host-console_session=unknown"}):
                async with client.post(url + "/logout", headers=headers) as reply:
                    assert reply.status == 204
                    cookie = reply.cookies["__Host-console_session"]
                    assert cookie.value == "" and cookie["max-age"] == "0" and cookie["secure"]
            assert (await status(viewer), await status(other)) == (401, 200)
            async with client.get(url + "/logout", headers=other) as reply:
                assert reply.status == 405
            assert await status(other) == 200
    asyncio.run(run())


def test_key_command_writes_only_the_digest(tmp_path, monkeypatch):
    path = tmp_path / "keys"

    def command(*args):
        return subprocess.run([sys.executable, "-m", "console.keys", "new", *args], capture_output=True, text=True,
                              cwd=console.ROOT)
    issued = [command("operator", "--file", str(path)), command("viewer", "--tenant", "alpha", "--file", str(path))]
    keys = [result.stdout.splitlines()[0].removeprefix("Console key (shown once): ") for result in issued]
    text = path.read_text(encoding="utf-8")
    assert text == key_line("operator", "-", keys[0]) + key_line("viewer", "alpha", keys[1])
    assert not any(key in text for key in keys)
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    for tenant in ("two words", "", " alpha", "tab\t"):
        assert command("viewer", "--tenant", tenant).returncode == 2
    assert command("root").returncode == 2
    assert command("viewer", "--days", "0").returncode == 2
    assert command("viewer", "--name", "a b").returncode == 2
    assert command("viewer", "--name", "asha").stdout.rstrip().endswith(" name=asha")
    line = command("viewer", "--days", "90").stdout.splitlines()[1].removeprefix("Key file line: ")
    assert 89 < (datetime.fromisoformat(line.split()[3]) - datetime.now(timezone.utc)).total_seconds() / 86400 <= 90
    monkeypatch.setenv("OPS_CONSOLE_KEYS_FILE", str(path))

    async def run():
        async with serve(console.create_app()) as url, aiohttp.ClientSession() as client:
            for key in keys:
                async with client.get(url + "/", headers=authorization(key)) as reply:
                    assert reply.status == 200
    asyncio.run(run())


def test_keys_and_their_sessions_expire(config, monkeypatch):
    keys, path = config
    clock, steps = console_auth.time, [0]
    monkeypatch.setattr(console_auth, "time", lambda: clock() + steps[0])
    now = datetime.now(timezone.utc)
    short, old = token_urlsafe(), token_urlsafe()
    with path.open("a", encoding="utf-8") as stream:
        for key, end in ((short, now + timedelta(minutes=5)), (old, now - timedelta(seconds=1))):
            stream.write(key_line("viewer", "-", key).rstrip() + f" {end.isoformat()}\n")

    async def run():
        async with serve(console.create_app()) as url, aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as client:
            async def status(headers):
                async with client.get(url + "/", headers=headers) as reply:
                    return reply.status
            assert await status(authorization(short)) == 200 and await status(authorization(old)) == 401
            async with client.post(url + "/login", json={"key": old}) as reply:
                assert reply.status == 401
            async with client.post(url + "/login", json={"key": short}) as reply:
                cookie = reply.cookies["__Host-console_session"]
            assert 290 <= int(cookie["max-age"]) <= 300
            session = {"Cookie": f"__Host-console_session={cookie.value}"}
            assert await status(session) == 200
            steps[0] = 301
            assert await status(authorization(short)) == 401 and await status(session) == 401
            assert await status(authorization(keys["viewer"])) == 200
    asyncio.run(run())


@pytest.mark.parametrize("end", ["2027-01-01", "2027-01-01T00:00:00", "never"])
def test_a_key_line_needs_a_full_expiry_time(config, end):
    _, path = config
    path.write_text(key_line("viewer", "-", "x").rstrip() + f" {end}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Cannot load Console keys file"):
        console.create_app()


def test_tenant_responses_do_not_leak_other_tenant(config, monkeypatch):
    keys, _ = config
    monkeypatch.setattr(console, "slo_targets", lambda: {"alpha": 4, "beta": 987654})
    monkeypatch.setattr(console, "curves", lambda: {"curves": []})
    monkeypatch.setattr(console, "whatif", lambda p, o, c, group: {"group": group})
    monkeypatch.setattr(console, "blame_example", lambda: {"beta": 78123})
    class Prom:
        label = "test"
        async def instant(self, session, expr):
            if expr == console.VECTORS["predictive"]:
                return [{"metric": {"alertname": "PrivateAlert", "group": "beta"}}]
            return [{"metric": {"group": "alpha"}, "value": [0, "7"]},
                    {"metric": {"group": "beta"}, "value": [0, "78123"]}]
        async def range(self, session, expr):
            return [{"values": [[0, "88051"]]}]

    async def run():
        async with serve(console.create_app(Prom())) as url, aiohttp.ClientSession() as client:
            headers = authorization(keys["tenant"])
            for path, status in [
                ("/", 200), ("/static/index.html", 200),
                ("/api/state", 200), ("/api/twin/curves", 200),
                ("/api/twin/whatif?prompt=1&output=2&concurrency=3", 200),
                ("/api/twin/whatif?prompt=1&output=2&concurrency=3&group=beta", 403),
                ("/api/twin/blame", 403),
            ]:
                async with client.get(url + path, headers=headers) as reply:
                    assert reply.status == status
                    if path != "/" and not path.startswith("/static"):
                        body = await reply.text()
                        assert all(marker not in body for marker in ("beta", "78123", "88051", "987654"))
                    if path == "/api/state":
                        state = await reply.json()
                        assert state["groups"] == {"alpha": dict.fromkeys(
                            ("ttft_p95", "group_rate", "group_inflight", "group_tokens", "group_rejected"), 7)}
                        assert state["slos"] == {"alpha": 4}
                    if path.endswith("concurrency=3"):
                        assert await reply.json() == {"group": "alpha"}
            async with client.get(url + "/api/state", headers=authorization(keys["other"])) as reply:
                state = await reply.json()
                assert reply.status == 200 and set(state["groups"]) == {"beta"}
                assert state["groups"]["beta"]["group_tokens"] == 78123
                assert state["slos"] == {"beta": 987654}
    asyncio.run(run())


def test_prometheus_credential_stays_server_side(config, tmp_path, monkeypatch):
    keys, _ = config
    secret = token_urlsafe()
    user = token_urlsafe()
    password_file = tmp_path / "pass"
    password_file.write_text(secret, encoding="utf-8")
    encoded = base64.b64encode(f"{user}:{secret}".encode()).decode()
    monkeypatch.setattr(console, "curves", lambda: {})
    monkeypatch.setattr(console, "whatif", lambda *args: {})
    monkeypatch.setattr(console, "blame_example", lambda: {})
    async def run():
        seen = []
        async def query(request):
            seen.append(request.headers.get("Authorization"))
            return web.json_response({"status": "success", "data": {"result": []}})
        fake = web.Application()
        fake.router.add_get("/api/v1/{api}", query)
        async with serve(fake) as prom_url:
            prom = console.Prometheus(prom_url, user, password_file)
            async with serve(console.create_app(prom)) as url, aiohttp.ClientSession() as client:
                headers = authorization(keys["admin"])
                for method, target in ROUTES.items():
                    verb, path = method
                    if target.endswith("/whatif"):
                        target += "?prompt=1&output=2&concurrency=3"
                    kwargs = {"json": {"key": keys["admin"]}} if verb == "POST" and path == "/login" else {}
                    async with client.request(verb, url + target, headers=headers, **kwargs) as reply:
                        # Without a body or a scenario the Studio answers 400, and that is after the credential check too.
                        assert reply.status == (204 if path == "/logout" else 400 if path.startswith("/api/studio/") else 200)
                        output = str(reply.headers) + await reply.text()
                        assert all(value not in output for value in (user, secret, encoded))
                assert seen and set(seen) == {f"Basic {encoded}"}
    asyncio.run(run())


async def metric(client, url, name):
    async with client.get(url + "/healthz") as reply:
        assert reply.status == 200
        return {sample.labels.get("reason"): sample.value
                for family in text_string_to_metric_families(await reply.text())
                for sample in family.samples if sample.name == name}


def test_rejection_metrics_are_bounded(config):
    keys, _ = config
    async def run():
        async with serve(console.create_app()) as url, aiohttp.ClientSession() as client:
            for path, headers, status in [
                ("/", {}, 401), ("/", authorization("wrong"), 401),
                ("/api/twin/blame", authorization(keys["viewer"]), 403),
            ]:
                async with client.get(url + path, headers=headers) as reply:
                    assert reply.status == status
            assert await metric(client, url, "console_auth_rejections_total") == {
                "missing": 1, "invalid": 1, "role": 1, "tenant": 0, "csrf": 0,
            }
    asyncio.run(run())


def test_malformed_reload_keeps_keys_and_counts_failure(config, caplog, monkeypatch):
    keys, path = config
    monkeypatch.setattr(console, "AUTH_RELOAD_SECONDS", 0.03, raising=False)
    async def run():
        async with serve(console.create_app()) as url, aiohttp.ClientSession() as client:
            async with client.post(url + "/login", json={"key": keys["viewer"]}) as reply:
                assert reply.status == 200
                cookie = {"__Host-console_session": reply.cookies["__Host-console_session"].value}
            previous = await metric(client, url, "console_auth_reload_failures_total")
            assert previous == {None: 0}
            invalid_edit = token_urlsafe()
            path.write_text(invalid_edit, encoding="utf-8")
            async with asyncio.timeout(3):
                while (await metric(client, url, "console_auth_reload_failures_total"))[None] == 0:
                    await asyncio.sleep(0.01)
            async with client.get(url + "/", cookies=cookie) as reply:
                assert reply.status == 200
            assert "Console key reload failed; keeping previous keys" in caplog.text
            assert invalid_edit not in caplog.text
            new_key = token_urlsafe()
            replacement = path.with_suffix(".new")
            replacement.write_text(key_line("viewer", "-", new_key), encoding="utf-8")
            replacement.replace(path)
            async with asyncio.timeout(3):
                while True:
                    async with client.get(url + "/", headers=authorization(new_key)) as reply:
                        if reply.status == 200:
                            break
                    await asyncio.sleep(0.01)
            async with client.get(url + "/", cookies=cookie) as reply:
                assert reply.status == 401
            async with client.get(url + "/", headers=authorization(keys["viewer"])) as reply:
                assert reply.status == 401
    asyncio.run(run())


def test_missing_key_file_setting_fails_closed(monkeypatch):
    monkeypatch.delenv("OPS_CONSOLE_KEYS_FILE", raising=False)
    async def run():
        async with serve(console.create_app()) as url, aiohttp.ClientSession() as client:
            async with client.get(url + "/", headers=authorization("arbitrary")) as reply:
                assert reply.status == 401
    asyncio.run(run())
