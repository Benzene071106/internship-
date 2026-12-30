"""Two Consoles and one PostgreSQL: sign-ins, sign-outs, single sign-on and decisions count on both."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from secrets import token_urlsafe

import aiohttp
import pytest

import console.auth
import console.server
from console.auth import COOKIE
from postgres import postgres  # noqa: F401
from test_console_sso import private, setup  # noqa: F401
from test_gateway import serve
from twinloop.audit import AuditFilter
from twinloop.policy_changes import Changes
from twinloop.postgres_audit import PostgresAuditStore


@pytest.fixture
def shared(postgres, tmp_path, monkeypatch):  # noqa: F811
    keys = {role: token_urlsafe(32) for role in ("viewer", "admin")}
    path = tmp_path / "keys"

    def write(roles):
        path.write_text("".join(f"{role} - {sha256(keys[role].encode()).hexdigest()}\n" for role in roles), encoding="utf-8")
    write(keys)
    monkeypatch.setenv("OPS_CONSOLE_KEYS_FILE", str(path))
    monkeypatch.setenv("OPS_DATABASE_URL", postgres.url)
    monkeypatch.setattr(console.server, "AUTH_RELOAD_SECONDS", 0.05)
    return postgres, keys, write


def two_consoles(steps):
    async def run():
        async with serve(console.server.create_app()) as first, serve(console.server.create_app()) as second, \
                aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as client:
            async def call(url, path="/", sid=None, method="GET", **options):
                headers = {**({"Cookie": f"{COOKIE}={sid}"} if sid else {}), **options.pop("headers", {})}
                async with client.request(method, url + path, headers=headers, **options) as reply:
                    return reply.status, reply.cookies.get(COOKIE), await reply.text()

            async def sign_in(url, key):
                status, cookie, _ = await call(url, "/login", method="POST", json={"key": key})
                assert status == 200
                return cookie.value
            await steps(first, second, call, sign_in)
    asyncio.run(run())


def test_a_sign_in_and_a_sign_out_count_on_both(shared):
    postgres, keys, write = shared  # noqa: F811

    async def steps(first, second, call, sign_in):
        admin, viewer = await sign_in(first, keys["admin"]), await sign_in(second, keys["viewer"])
        for url in (first, second):
            assert (await call(url, sid=admin))[0] == (await call(url, sid=viewer))[0] == 200
            assert (await call(url, sid="A" * 43))[0] == 401
        assert postgres.query("SELECT count(*) FROM sessions") == "2"
        assert admin not in postgres.query("SELECT encode(id, 'escape'), data FROM sessions")
        assert (await call(first, "/logout", sid=admin, method="POST"))[0] == 204
        assert (await call(second, sid=admin))[0] == 401

        write(["admin"])  # The viewer's key is revoked.
        await asyncio.sleep(0.5)
        assert [(await call(url, sid=viewer))[0] for url in (first, second)] == [401, 401]
        admin = await sign_in(first, keys["admin"])
        postgres.query("UPDATE sessions SET expires = now()")
        assert (await call(second, sid=admin))[0] == 401
    two_consoles(steps)


def test_one_key_cannot_sign_the_others_out(shared, monkeypatch):
    postgres, keys, _ = shared  # noqa: F811
    monkeypatch.setattr(console.auth, "MAX_SESSIONS", 4)

    async def steps(first, second, call, sign_in):
        admin = await sign_in(first, keys["admin"])
        for number in range(7):
            last = await sign_in((first, second)[number % 2], keys["viewer"])
        assert (await call(second, sid=admin))[0] == (await call(first, sid=last))[0] == 200
        assert postgres.query("SELECT count(*) FROM sessions") == "4"
    two_consoles(steps)


def test_without_the_database_only_api_keys_work(shared):
    postgres, keys, _ = shared  # noqa: F811

    async def steps(first, second, call, sign_in):
        sid = await sign_in(first, keys["admin"])
        await asyncio.to_thread(postgres.kill)
        for url in (first, second):
            assert (await call(url, sid=sid))[0] == 503
            assert (await call(url, "/login", method="POST", json={"key": keys["admin"]}))[0] == 503
            assert (await call(url, headers={"Authorization": f"Bearer {keys['admin']}"}))[0] == 200
        whatif = "/api/twin/whatif?prompt=512&output=128&concurrency=4"
        assert (await call(first, whatif, headers={"Authorization": f"Bearer {keys['admin']}"}))[0] == 503
        await asyncio.to_thread(postgres.start)
        assert (await call(second, sid=sid))[0] == 200
        assert (await call(first, whatif, sid=sid))[0] == 200
    two_consoles(steps)
    assert len(PostgresAuditStore(postgres.url).query(AuditFilter(kind="verdicts"))) == 1


def test_single_sign_on_may_end_on_the_other_console(setup, postgres, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPS_DATABASE_URL", postgres.url)

    async def run():
        async with setup() as (browser, provider), serve(console.server.create_app()) as second:
            first = browser.url
            callback = await browser.to_callback()
            browser.url = second
            before, codes = dict(browser.cookies), dict(provider.codes)
            assert (await browser.get(callback))[0].status == 200
            assert (await browser.get("/"))[0].status == 200
            browser.url = first
            assert (await browser.get("/"))[0].status == 200
            # The same answer again, now on the first Console, with a provider that forgets which codes were used.
            browser.cookies, provider.codes = before, codes
            assert (await browser.get(callback))[0].status == 401
    asyncio.run(run())


def test_the_history_is_append_only_and_two_people_get_one_order(postgres):  # noqa: F811
    store = PostgresAuditStore(postgres.url)
    with ThreadPoolExecutor(8) as threads:  # The first use of the database, by several at once.
        numbers = list(threads.map(lambda n: store.record_event("m", f"s{n % 2}", {"n": n}), range(16)))
    records = store.query()
    assert sorted(numbers) == [record.id for record in records] == list(range(1, 17))
    assert {record.payload["n"] for record in store.query(AuditFilter(kind="events", subject="s1"))} == set(range(1, 16, 2))
    assert store.query(AuditFilter(since=records[3].timestamp, until=records[5].timestamp)) == records[3:5]
    for statement in ("UPDATE events SET subject = 'x'", "DELETE FROM events", "TRUNCATE events"):
        with pytest.raises(Exception):
            postgres.query(statement)
    assert store.query() == records
    with pytest.raises(ValueError):
        store.record_event("m", "s", {"value": float("nan")})
    assert Changes(store, "m").all() == []
