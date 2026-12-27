"""Attacks on the Console by someone with no key, or with a low-privilege one, against the other people who use it."""
import asyncio
import os
import re

import aiohttp
import pytest

import console.auth
import console.server as console_server
import console.sso as sso
from conftest import bearer
from test_attack_console import COOKIE, get, sign_in
from test_console_sso import private, setup  # noqa: F401  (fixtures)
from test_gateway import serve


def test_strangers_cannot_cancel_other_peoples_sign_ins(setup):  # noqa: F811
    """Abuse: starting thousands of sign-ins without a key, so that nobody else can finish theirs."""
    async def run():
        async with setup() as (browser, _):
            callback = await browser.to_callback()
            cookies = dict(browser.cookies)
            for _ in range(1100):
                browser.cookies = {}
                await browser.get("/login/oidc")
            browser.cookies = cookies
            assert (await browser.get(callback))[0].status == 200
    asyncio.run(run())


def test_one_key_cannot_sign_the_others_out(ops_console, monkeypatch):
    """Abuse: a viewer who signs in over and over until the session table drops the admin's session."""
    monkeypatch.setattr(console.auth, "MAX_SESSIONS", 5)

    async def run():
        async with ops_console() as (client, url, keys):
            admin, _ = await sign_in(client, url, keys["admin"])
            for _ in range(8):
                last, _ = await sign_in(client, url, keys["viewer"])
            for sid in (admin, last):
                assert (await get(client, url + "/", {"Cookie": f"{COOKIE}={sid}"}))[0] == 200
    asyncio.run(run())


def test_one_person_has_one_owner_for_all_sso_sessions(setup, monkeypatch):  # noqa: F811
    """Abuse: the same flood through single sign-on, where every sign-in used to look like a different person."""
    monkeypatch.setattr(console.auth, "MAX_SESSIONS", 3)

    async def run():
        async with setup() as (browser, provider):
            async def enter(subject):
                provider.claims = {"sub": subject, "roles": ["view"]}
                browser.cookies = {}
                assert (await browser.get(await browser.to_callback()))[0].status == 200
                return dict(browser.cookies)
            first = await enter("ann")
            for _ in range(5):
                await enter("bob")
            browser.cookies = first
            assert (await browser.get("/"))[0].status == 200
    asyncio.run(run())


@pytest.mark.parametrize("query", [
    "prompt=0&output=1&concurrency=1", "prompt=1&output=-1&concurrency=1", "prompt=1&output=1&concurrency=" + "9" * 400,
    "prompt=" + "9" * 4000 + "&output=1&concurrency=1", "prompt=1&output=1&concurrency=1&group=" + "g" * 129,
    "prompt=1&output=1&concurrency=1&group=a%00b", "prompt=1&output=1&concurrency=1&group="])
def test_hostile_whatif_numbers_are_client_errors(ops_console, query):
    """Abuse: numbers that overflow the model, and text that would fill the What-if history."""
    async def run():
        async with ops_console() as (client, url, keys):
            assert (await get(client, f"{url}/api/twin/whatif?{query}", bearer(keys["operator"])))[0] == 400
    asyncio.run(run())


def test_whatif_history_is_not_in_a_shared_folder(monkeypatch, tmp_path):
    """Tampering: another user of the host plants the What-if history at its well-known name in /tmp."""
    monkeypatch.delenv("CONSOLE_AUDIT", raising=False)
    monkeypatch.setattr(console_server.tempfile, "tempdir", str(tmp_path))
    console_server.whatif_history.cache_clear()
    path = console_server.whatif_history()
    assert path == console_server.whatif_history() and path.parent.parent == tmp_path
    if os.name != "nt":
        assert path.parent.stat().st_mode & 0o077 == 0
    monkeypatch.setenv("CONSOLE_AUDIT", str(tmp_path / "chosen.sqlite"))
    console_server.whatif_history.cache_clear()
    assert console_server.whatif_history() == tmp_path / "chosen.sqlite"
    console_server.whatif_history.cache_clear()


def test_a_reload_loop_does_not_overload_prometheus(ops_console, monkeypatch):
    """Abuse: a viewer reloading the page in a loop. Prometheus also evaluates the alerts, so it must not be drowned."""
    async def run():
        async with ops_console() as (client, url, keys):
            from conftest import Prom
            calls, instant = [], Prom.instant

            async def counted(self, session, expr):
                calls.append(expr)
                await asyncio.sleep(0.01)
                return await instant(self, session, expr)
            monkeypatch.setattr(Prom, "instant", counted)
            replies = await asyncio.gather(*(get(client, url + "/api/state", bearer(keys["viewer"])) for _ in range(30)))
            assert {status for status, _ in replies} == {200}
            once = len(calls)
            assert once == len(set(calls))
            alpha = (await get(client, url + "/api/state", bearer(keys["alpha"])))[1]
            assert len(calls) > once and "beta" not in alpha  # The shared answer is never another tenant's.
    asyncio.run(run())


def test_pages_forbid_foreign_scripts_and_framing(ops_console):
    """Injection: script smuggled into a page, or the page shown inside another site's frame."""
    async def run():
        async with ops_console() as (client, url, keys):
            for path, key in (("/login", None), ("/", "viewer"), ("/api/state", "viewer"), ("/healthz", None), ("/", None),
                              ("/api/twin/blame", "viewer"), ("/no-such-route", "admin")):
                async with client.get(url + path, headers=bearer(keys[key]) if key else {}) as reply:
                    policy = reply.headers["Content-Security-Policy"]
                    assert "frame-ancestors 'none'" in policy and "default-src 'none'" in policy
                    scripts = re.search(r"script-src ([^;]*)", policy)[1]
                    assert "unsafe" not in scripts and "*" not in scripts and "http" not in scripts
                    assert reply.headers["X-Content-Type-Options"] == "nosniff" and reply.headers["X-Frame-Options"] == "DENY"
                    assert reply.headers["Referrer-Policy"] == "no-referrer"
    asyncio.run(run())
