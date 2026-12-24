import asyncio
from datetime import datetime, timedelta, timezone
import gc
import json
from secrets import token_urlsafe
import tracemalloc

import pytest

from conftest import bearer, digest, raw, request_bytes

BODY = b'{"prompt": "x"}'
PATHS = ("/v1/completions", "/v1/chat/completions")


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def post(client, url, headers=None, body=None, path=PATHS[0]):
    async with client.post(url + path, headers=headers or {}, json=body or {"prompt": "x"}) as reply:
        return reply.status, await reply.text()


# Authentication bypass

@pytest.mark.parametrize("template", [
    None, "", "Bearer", "Bearer ", "Basic {key}", "{key}", "Token {key}", "Bearer  {key}", "Bearer\t{key}",
    "Bearer {key} extra", "Bearer {key},", "Bearer \"{key}\"", "Bearer {key}, Bearer {key}", "Bearer={key}",
    "Bearer {digest}", "Bearer null", "Bearer undefined", "Bearer *", "Bearer {key}=",
])
def test_malformed_authorization_is_rejected(gateway, template):
    """Bypass: a missing, empty, padded, quoted, wrong-scheme or digest-as-key Authorization header."""
    async def run():
        async with gateway() as (_, url, keys, upstream, _):
            lines = [] if template is None else [
                "Authorization: " + template.format(key=keys["alpha"], digest=digest(keys["alpha"]))]
            for path in PATHS:
                status, reply = await raw(url, request_bytes("POST", path, *lines, body=BODY))
                assert status == 401, reply
                assert b"www-authenticate: bearer" in reply.lower()
            assert upstream.bodies == []
    asyncio.run(run())


def test_scheme_case_does_not_change_identity(gateway):
    """Bypass: odd casing of the Bearer scheme. It is legal HTTP, so it must give the same tenant, not a new path."""
    async def run():
        async with gateway() as (client, url, keys, _, log):
            for scheme in ("bearer", "BEARER", "bEaReR"):
                assert (await post(client, url, {"Authorization": f"{scheme} {keys['alpha']}"}))[0] == 200
                assert (await post(client, url, {"Authorization": f"{scheme} {token_urlsafe(32)}"}))[0] == 401
        assert {row["group"] for row in rows(log)} == {"alpha"}
    asyncio.run(run())


@pytest.mark.parametrize("order", [("alpha", "beta"), ("alpha", "wrong"), ("wrong", "alpha"), ("alpha", "alpha")])
def test_duplicate_authorization_headers_are_rejected(gateway, vault, order):
    """Bypass: two Authorization headers, hoping the proxy and the Gateway each read a different one."""
    async def run():
        async with gateway() as (_, url, keys, upstream, _):
            values = {**keys, "wrong": vault.key()}
            lines = [f"Authorization: Bearer {values[name]}" for name in order]
            assert (await raw(url, request_bytes("POST", PATHS[0], *lines, body=BODY)))[0] == 401
            assert upstream.bodies == []
    asyncio.run(run())


def test_key_outside_the_authorization_header_is_ignored(gateway):
    """Bypass: a valid key in the query string, a cookie, another header or the JSON body."""
    async def run():
        async with gateway() as (client, url, keys, upstream, _):
            key = keys["alpha"]
            for query in (f"?key={key}", f"?api_key={key}", f"?access_token={key}", f"?Authorization=Bearer%20{key}"):
                assert (await post(client, url + PATHS[0] + query, path=""))[0] == 401
            for headers in ({"X-Api-Key": key}, {"Cookie": f"Authorization=Bearer {key}"},
                            {"Proxy-Authorization": f"Bearer {key}"}, {"X-Forwarded-Authorization": f"Bearer {key}"}):
                assert (await post(client, url, headers))[0] == 401
            assert (await post(client, url, body={"prompt": "x", "api_key": key, "Authorization": f"Bearer {key}"}))[0] == 401
            assert upstream.bodies == []
    asyncio.run(run())


def test_method_override_and_other_methods(gateway):
    """Bypass: another HTTP method, or an override header, to reach the handler without the check."""
    async def run():
        async with gateway() as (_, url, keys, upstream, _):
            for method in ("GET", "HEAD", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"):
                for lines in ([], [f"Authorization: Bearer {keys['alpha']}"]):
                    status, _ = await raw(url, request_bytes(method, PATHS[0], "X-HTTP-Method-Override: POST", *lines, body=BODY))
                    assert status == 405, method
            status, _ = await raw(url, request_bytes("POST", PATHS[0], "X-HTTP-Method-Override: GET", body=BODY))
            assert status == 401
            assert upstream.bodies == []
    asyncio.run(run())


@pytest.mark.parametrize("target", [
    "//v1/completions", "/v1//completions", "/v1/completions/", "/V1/completions", "/v1/./completions",
    "/health/../v1/completions", "/v1/%63ompletions", "/v1%2fcompletions", "/v1/completions;x=1", "/v1/completions%00",
    "/metrics/../v1/completions", "http://upstream/v1/completions", "/v1/completions?x=/health", "*",
])
def test_route_variants_never_reach_the_upstream(gateway, target):
    """Bypass: slash, dot-segment, case, percent-encoding and absolute-form variants of a protected route."""
    async def run():
        async with gateway() as (_, url, _, upstream, _):
            status, reply = await raw(url, request_bytes("POST", target, body=BODY))
            assert status in {400, 401, 404, 405}, reply
            assert upstream.bodies == []
    asyncio.run(run())


def test_request_smuggling_is_refused(gateway):
    """Bypass: Content-Length with Transfer-Encoding, to hide a second request from a front proxy."""
    async def run():
        async with gateway() as (_, url, keys, upstream, _):
            hidden = f"POST /v1/completions HTTP/1.1\r\nHost: test\r\nAuthorization: Bearer {keys['beta']}\r\n\r\n"
            for lines in ([f"Content-Length: {5 + len(hidden)}", "Transfer-Encoding: chunked"],
                          ["Content-Length: 5", "Content-Length: 6"], ["Transfer-Encoding: chunked, identity"]):
                data = request_bytes("POST", PATHS[0], f"Authorization: Bearer {keys['alpha']}", *lines)
                status, _ = await raw(url, data + b"0\r\n\r\n" + hidden.encode())
                assert status == 400, lines
            assert upstream.bodies == []
    asyncio.run(run())


# Tenant impersonation

@pytest.mark.parametrize("group", ["beta", "ALPHA", "Alpha", "alph\u0430", "\uff41lpha", "alpha\u200b", "alpha,beta", "",
                                   "*", "-", "a" * 7000, "../beta", "alpha beta"])
def test_forged_group_header_is_forbidden(gateway, group):
    """Impersonation: X-Group naming another tenant, a case variant, a Unicode look-alike or a very long name."""
    async def run():
        async with gateway() as (_, url, keys, upstream, _):
            head = request_bytes("POST", PATHS[0], f"Authorization: Bearer {keys['alpha']}", "X-Group: @@", body=BODY)
            status, reply = await raw(url, head.replace(b"@@", group.encode()))
            assert status == 403, reply
            assert b"beta" not in reply and b"alpha" not in reply
            assert upstream.bodies == []
    asyncio.run(run())


def test_second_group_header_and_null_bytes(gateway):
    """Impersonation: a correct X-Group followed by a forged one, and control bytes inside a header."""
    async def run():
        async with gateway() as (_, url, keys, upstream, _):
            auth = f"Authorization: Bearer {keys['alpha']}"
            assert (await raw(url, request_bytes("POST", PATHS[0], auth, "X-Group: alpha", "X-Group: beta", body=BODY)))[0] == 403
            for line in ("X-Group: alpha\0beta", "X-Group: alpha\nX-Group: beta\0", f"{auth}\0"):
                status, _ = await raw(url, request_bytes("POST", PATHS[0], auth, line, body=BODY))
                assert status in {400, 401, 403}, repr(line)
            assert upstream.bodies == []
    asyncio.run(run())


def test_identity_comes_only_from_the_key(gateway):
    """Impersonation: proxy identity headers and tenant-like JSON fields that name another tenant."""
    async def run():
        async with gateway() as (client, url, keys, upstream, log):
            for name in ("X-Forwarded-For", "X-Forwarded-User", "X-Forwarded-Group", "X-Real-IP", "Forwarded", "X-Tenant",
                         "X-User", "X-Remote-User", "Remote-User", "X_Group", "Tenant"):
                assert (await post(client, url, {**bearer(keys["alpha"]), name: "beta"}))[0] == 200
            for field, status in {"group": 400, "tenant": 400, "X-Group": 400, "user": 200}.items():
                assert (await post(client, url, bearer(keys["alpha"]), {"prompt": "x", field: "beta"}))[0] == status
            async with client.get(url + "/metrics") as reply:
                metrics = await reply.text()
            for headers in upstream.headers:
                assert "Authorization" not in headers and "X-Group" not in headers
                assert all(value != "beta" for value in headers.values())
        assert {row["group"] for row in rows(log)} == {"alpha"} and len(rows(log)) == 15
        assert 'group="beta"' not in metrics
    asyncio.run(run())


def test_forged_group_does_not_spend_the_other_tenants_budget(gateway, tmp_path):
    """Impersonation: burning another tenant's daily token budget by naming it."""
    (tmp_path / "policy.yaml").write_text("daily_token_budget: {beta: 1}\n", encoding="utf-8")

    async def run():
        async with gateway(policy_path=str(tmp_path / "policy.yaml")) as (client, url, keys, upstream, _):
            for _ in range(5):
                assert (await post(client, url, {**bearer(keys["alpha"]), "X-Group": "beta"}))[0] == 403
            assert upstream.bodies == []
            assert (await post(client, url, bearer(keys["beta"])))[0] == 200
            assert (await post(client, url, bearer(keys["beta"])))[0] == 429
            assert (await post(client, url, bearer(keys["alpha"])))[0] == 200
    asyncio.run(run())


# Privilege escalation

def test_revoked_expired_future_and_unscoped_keys(gateway, vault):
    """Escalation: replaying a revoked or expired key, using a key early, or using a key without the infer scope."""
    now = datetime.now(timezone.utc)
    hour = timedelta(hours=1)
    cases = {"revoked": ({"revoked_at": (now - hour).isoformat()}, ["infer"], 401),
             "revoked-later": ({"revoked_at": (now + hour).isoformat()}, ["infer"], 401),
             "expired": ({"not_after": (now - hour).isoformat()}, ["infer"], 401),
             "early": ({"not_before": (now + hour).isoformat()}, ["infer"], 401),
             "no-scope": ({}, [], 403), "other-scope": ({}, ["INFER", "admin"], 403)}
    issued = {name: vault.key() for name in cases}
    records = [{"name": name, "scopes": scopes, "keys": [{"id": "k", "sha256": digest(issued[name]), **fields}]}
               for name, (fields, scopes, _) in cases.items()]

    async def run():
        async with gateway(records) as (client, url, _, upstream, _):
            for name, (_, _, expected) in cases.items():
                status, text = await post(client, url, bearer(issued[name]))
                assert status == expected, name
                assert not any(word in text.lower() for word in ("revoked", "expired", "scope", name))
            assert upstream.bodies == []
    asyncio.run(run())


# Cross-tenant data

def test_rejections_do_not_name_tenants(gateway):
    """Cross-tenant: probing whether a tenant exists through error text or the rejection metrics."""
    async def run():
        async with gateway() as (client, url, keys, _, _):
            real = await post(client, url, {**bearer(keys["alpha"]), "X-Group": "beta"})
            fake = await post(client, url, {**bearer(keys["alpha"]), "X-Group": "no-such-tenant"})
            assert real == fake and real[0] == 403
            async with client.get(url + "/metrics") as reply:
                metrics = await reply.text()
            assert not any(name in metrics for name in ('"alpha"', '"beta"', "no-such-tenant"))
    asyncio.run(run())


# Abuse

def test_oversized_headers_are_refused(gateway):
    """Abuse: a 100 kB Authorization header."""
    async def run():
        async with gateway() as (client, url, keys, upstream, _):
            status, _ = await raw(url, request_bytes("POST", PATHS[0], "Authorization: Bearer " + "A" * 100_000, body=BODY))
            assert status in {None, 400, 431}
            assert upstream.bodies == []
            assert (await post(client, url, bearer(keys["alpha"])))[0] == 200
    asyncio.run(run())


@pytest.mark.parametrize("depth", [1100, 100_000])
def test_deeply_nested_json_is_a_client_error(gateway, depth):
    """Abuse: JSON nested past the parser's recursion limit."""
    async def run():
        async with gateway() as (client, url, keys, upstream, _):
            async with client.post(url + PATHS[0], data=b"[" * depth, headers=bearer(keys["alpha"])) as reply:
                assert reply.status == 400
            assert upstream.bodies == []
    asyncio.run(run())


def test_ten_thousand_bad_keys_stay_bounded(gateway, tmp_path):
    """Abuse: 10 000 distinct bad keys, to grow memory, metric series or the audit file."""
    async def run():
        async with gateway() as (client, url, keys, upstream, _):
            async def burst(count):
                async def worker():
                    return {(await post(client, url, bearer(token_urlsafe(32))))[0] for _ in range(count // 50)}
                assert set().union(*await asyncio.gather(*(worker() for _ in range(50)))) == {401}

            async def series():
                async with client.get(url + "/metrics") as reply:
                    return {line.rsplit(" ", 1)[0] for line in (await reply.text()).splitlines() if line[0] != "#"}
            await burst(500)
            before = await series()
            gc.collect()
            tracemalloc.start()
            await burst(9_500)
            gc.collect()
            grown, _ = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            assert await series() == before
            assert grown < 1_000_000, f"{grown} bytes still held after 9 500 rejected keys"
            assert upstream.bodies == []
            assert (await post(client, url, bearer(keys["alpha"])))[0] == 200
        assert len((tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()) < 200
    asyncio.run(run())


def test_slow_headers_do_not_block_other_clients(gateway):
    """Abuse: 200 connections that never finish their headers. They are not closed (see docs), but others are served."""
    async def run():
        async with gateway() as (client, url, keys, _, _):
            port = int(url.rsplit(":", 1)[1])
            held = [await asyncio.open_connection("127.0.0.1", port) for _ in range(200)]
            try:
                for _, writer in held:
                    writer.write(b"POST /v1/completions HTTP/1.1\r\nHost: test\r\nX-Slow: ")
                for _ in range(5):
                    assert (await asyncio.wait_for(post(client, url, bearer(keys["alpha"])), 5))[0] == 200
            finally:
                for _, writer in held:
                    writer.close()
    asyncio.run(run())
