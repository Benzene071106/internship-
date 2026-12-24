import asyncio
from hashlib import sha256
import json
import re
import os
from secrets import token_urlsafe
import subprocess
import sys

from prometheus_client.parser import text_string_to_metric_families
import pytest

from test_gateway_auth import gateway, post


def populate(path):
    from audit.log import append

    for actor in ("alpha", "beta", "gamma"):
        head = append(path, actor=actor, action="reload", target="gateway", outcome="ok")
    return head


def command(path, *args):
    return subprocess.run([sys.executable, "-m", "audit.verify", str(path), *args],
                          capture_output=True, text=True)


def test_clean_chain(tmp_path):
    path = tmp_path / "audit"
    head = populate(path)
    result = command(path, "--expect-head", head, "--expect-count", "3")
    assert result.returncode == 0, result.stdout
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["hash"] == head and rows[-1]["prev_hash"] == rows[-2]["hash"]


@pytest.mark.parametrize("alter,line,reason", [
    ("edit", 2, "edited"),
    ("delete", 2, "deleted or reordered"),
    ("swap", 2, "deleted or reordered"),
    ("partial", 3, "truncated"),
])
def test_broken_chain(tmp_path, alter, line, reason):
    path = tmp_path / "audit"
    populate(path)
    rows = path.read_bytes().splitlines(keepends=True)
    if alter == "edit":
        rows[1] = rows[1].replace(b"beta", b"bXta")
    elif alter == "delete":
        del rows[1]
    elif alter == "swap":
        rows[1], rows[2] = rows[2], rows[1]
    else:
        rows[2] = rows[2][:-2]
    path.write_bytes(b"".join(rows))
    result = command(path)
    assert result.returncode == 1 and f"line {line}" in result.stdout
    assert reason in result.stdout


def test_tail_deletion_needs_checkpoint(tmp_path):
    path = tmp_path / "audit"
    head = populate(path)
    path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:2]))
    assert command(path).returncode == 0
    result = command(path, "--expect-head", head, "--expect-count", "3")
    assert result.returncode == 1 and "line 3" in result.stdout
    assert command(path, "--expect-head", head).returncode == 1


@pytest.mark.parametrize("field", ["key", "token", "password", "digest"])
def test_secret_fields_rejected(tmp_path, field):
    from audit.log import append

    path = tmp_path / "audit"
    with pytest.raises(ValueError, match="audit fields"):
        append(path, actor="service", action="test", target="gateway", outcome="test",
               **{field: "private"})
    assert not path.exists()


def test_gateway_rejection_and_reload_log_only_safe_fields(tmp_path, monkeypatch):
    import gateway.app as app

    path = tmp_path / "audit"
    monkeypatch.setenv("OPS_AUDIT_LOG", str(path))
    monkeypatch.setattr(app, "AUTH_RELOAD_SECONDS", 0.03)
    keys = {tenant: token_urlsafe() for tenant in ("alpha", "beta")}
    wrong = token_urlsafe()

    async def run():
        async with gateway(tmp_path, keys) as (client, url, config, data):
            assert (await post(client, url, wrong))[0] == 401
            assert (await post(client, url, keys["alpha"], headers={"X-Group": "beta"}))[0] == 403
            assert path.is_file()
            config.write_text("tenants: [", encoding="utf-8")
            async with asyncio.timeout(4):
                while "failed" not in path.read_text(encoding="utf-8"):
                    await asyncio.sleep(0.02)
            replacement = config.with_suffix(".new")
            import yaml
            replacement.write_text(yaml.safe_dump(data), encoding="utf-8")
            replacement.replace(config)
            async with asyncio.timeout(4):
                while '"outcome":"ok"' not in path.read_text(encoding="utf-8"):
                    await asyncio.sleep(0.02)

    asyncio.run(run())
    contents = path.read_text(encoding="utf-8")
    for key in (*keys.values(), wrong):
        if key in contents or sha256(key.encode()).hexdigest() in contents:
            pytest.fail("Credential material leaked into the audit file", pytrace=False)
    rows = [json.loads(line) for line in contents.splitlines()]
    assert [row["outcome"] for row in rows if row["action"] == "auth_rejected"] == ["unknown", "group_mismatch"]
    assert [row["actor"] for row in rows if row["action"] == "auth_rejected"] == ["anonymous", "alpha"]
    assert all(row["actor"] == "service" for row in rows if row["action"] == "key_reload")
    assert command(path).returncode == 0


def fail_scan(stream):
    pytest.fail("append called the full-file verifier", pytrace=False)


def test_append_checks_only_last_record(tmp_path, monkeypatch):
    import audit.log as log

    path = tmp_path / "audit"
    head = populate(path)
    with monkeypatch.context() as patch:
        patch.setattr(log, "scan", fail_scan)
        new_head = log.append(path, actor="service", action="key_reload", target="gateway", outcome="ok")
    last = json.loads(path.read_bytes().splitlines()[-1])
    assert last["prev_hash"] == head and last["hash"] == new_head
    assert log.verify(path) == (new_head, 4)


def test_append_refuses_partial_tail_without_scanning(tmp_path, monkeypatch):
    import audit.log as log

    path = tmp_path / "audit"
    populate(path)
    partial = path.read_bytes()[:-1]
    path.write_bytes(partial)
    monkeypatch.setattr(log, "scan", fail_scan)
    with pytest.raises(log.BrokenChain, match="truncated"):
        log.append(path, actor="service", action="key_reload", target="gateway", outcome="ok")
    assert path.read_bytes() == partial


async def counter(client, url, name, labels=None):
    async with client.get(url + "/metrics") as response:
        metrics = await response.text()
    found = [sample.value for family in text_string_to_metric_families(metrics) for sample in family.samples
             if sample.name == name and sample.labels == (labels or {})]
    assert len(found) == 1
    return found[0]


def test_gateway_throttles_audit_per_outcome(tmp_path, monkeypatch):
    import audit.trail

    path = tmp_path / "audit"
    monkeypatch.setenv("OPS_AUDIT_LOG", str(path))
    now = [10.0]
    monkeypatch.setattr(audit.trail, "monotonic", lambda: now[0])
    keys = {tenant: token_urlsafe() for tenant in ("alpha", "beta")}
    wrong = token_urlsafe()

    async def run():
        async with gateway(tmp_path, keys) as (client, url, _, _):
            responses = await asyncio.gather(*(post(client, url, wrong) for _ in range(500)))
            rejected = sum(status == 401 for status, _ in responses)
            assert rejected == 500
            assert path.read_bytes().count(b'"action":"auth_rejected"') == 1
            assert await counter(client, url, "gateway_audit_suppressed_total", {"reason": "unknown"}) == rejected - 1
            assert (await post(client, url))[0] == 401
            now[0] += 1
            assert (await post(client, url, wrong))[0] == 401
            rows = [json.loads(line) for line in path.read_bytes().splitlines()]
            assert rows[0]["action"] == "config_loaded" and re.fullmatch("[0-9a-f]{12}|unknown", rows[0]["outcome"])
            assert [row["outcome"] for row in rows[1:]] == ["unknown", "missing", "unknown"]
    asyncio.run(run())


def test_rotation_failure_keeps_gateway_live_and_retries(tmp_path, monkeypatch, caplog):
    import audit.log as log
    import gateway.app as app
    import yaml

    path = tmp_path / "audit"
    monkeypatch.setenv("OPS_AUDIT_LOG", str(path))
    monkeypatch.setenv("OPS_AUDIT_MAX_BYTES", "640")  # Room for the start record and one more.
    monkeypatch.setattr(app, "AUTH_RELOAD_SECONDS", 0.03)
    keys = {tenant: token_urlsafe() for tenant in ("alpha", "beta")}
    good_rotate = getattr(log, "rotate", None)
    def unavailable(*args):
        raise PermissionError
    monkeypatch.setattr(log, "rotate", unavailable, raising=False)

    async def run():
        async with gateway(tmp_path, keys) as (client, url, config, data):
            assert (await post(client, url, token_urlsafe()))[0] == 401
            assert (await post(client, url))[0] == 401
            assert (await post(client, url, keys["alpha"], headers={"X-Group": "other"}))[0] == 403
            assert (await post(client, url, keys["alpha"]))[0] == 200
            # The missing key, the wrong X-Group and the first use of a key.
            assert await counter(client, url, "gateway_audit_dropped_total") == 3
            assert await counter(client, url, "gateway_audit_rotation_failures_total") == 3
            assert caplog.text.count("Gateway audit rotation failed") == 1
            replacement = config.with_suffix(".new")
            replacement.write_text(yaml.safe_dump(data), encoding="utf-8")
            replacement.replace(config)
            async with asyncio.timeout(4):
                while b'"action":"key_reload"' not in path.read_bytes():
                    await asyncio.sleep(0.02)
            assert await counter(client, url, "gateway_audit_dropped_total") == 3
            monkeypatch.setattr(log, "rotate", good_rotate)
            # The revoked/expired reasons are unnecessary here: a new actor creates an independent slot.
            assert (await post(client, url, keys["beta"], headers={"X-Group": "other"}))[0] == 403
            assert await counter(client, url, "gateway_audit_rotations_total") == 1
            assert b'"action":"key_reload"' in path.with_suffix(".1").read_bytes()
    asyncio.run(run())


def test_rotation_continues_chain_and_bounds_kept_files(tmp_path):
    from audit.log import append, verify

    path = tmp_path / "audit"
    kwargs = {"actor": "service", "action": "key_reload", "target": "gateway", "outcome": "ok"}
    head = append(path, max_bytes=350, keep=2, **kwargs)
    next_head = append(path, max_bytes=350, keep=2, **kwargs)
    assert verify(path.with_suffix(".1")) == (head, 1)
    assert command(path).returncode == 1
    result = command(path, "--prev-head", head, "--expect-head", next_head, "--expect-count", "1")
    assert result.returncode == 0
    for _ in range(3):
        append(path, max_bytes=350, keep=2, **kwargs)
    assert sorted(p.name for p in tmp_path.glob("audit.[0-9]*")) == ["audit.1", "audit.2"]
    append(path, max_bytes=350, keep=1, **kwargs)
    assert sorted(p.name for p in tmp_path.glob("audit.[0-9]*")) == ["audit.1"]


def test_rejection_slots_per_tenant_and_reload_survives_flood(tmp_path, monkeypatch):
    import audit.trail
    import gateway.app as app

    path = tmp_path / "audit"
    monkeypatch.setenv("OPS_AUDIT_LOG", str(path))
    monkeypatch.setattr(audit.trail, "monotonic", lambda: 42)
    monkeypatch.setattr(app, "AUTH_RELOAD_SECONDS", 0.03)
    keys = {tenant: token_urlsafe() for tenant in ("alpha", "beta")}

    async def run():
        async with gateway(tmp_path, keys) as (client, url, config, data):
            started = await asyncio.gather(*(
                post(client, url, keys[tenant], headers={"X-Group": "other"})
                for tenant in ("alpha", "beta") for _ in range(20)
            ))
            assert all(status == 403 for status, _ in started)
            config.write_text("tenants: [", encoding="utf-8")
            async with asyncio.timeout(4):
                while path.read_bytes().count(b'"action":"key_reload"') < 2:
                    await asyncio.sleep(0.02)
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        assert sorted(row["actor"] for row in rows if row["action"] == "auth_rejected") == ["alpha", "beta"]
    asyncio.run(run())


def test_scope_rejection_audit_uses_tenant_and_excludes_credential(tmp_path, monkeypatch):
    from test_gateway_auth import entry

    path = tmp_path / "audit"
    monkeypatch.setenv("OPS_AUDIT_LOG", str(path))
    keys = {tenant: token_urlsafe() for tenant in ("alpha", "beta")}
    records = [{"name": "alpha", "scopes": [], "keys": [entry(keys["alpha"])]}]

    async def run():
        async with gateway(tmp_path, keys, records=records) as (client, url, _, _):
            assert (await post(client, url, keys["alpha"]))[0] == 403
    asyncio.run(run())
    contents = path.read_text(encoding="utf-8")
    if keys["alpha"] in contents or sha256(keys["alpha"].encode()).hexdigest() in contents:
        pytest.fail("Credential material leaked into the audit file", pytrace=False)
    row = json.loads(contents.splitlines()[1])
    assert row["actor"] == "alpha" and row["outcome"] == "scope"


def test_console_audit_events(tmp_path, monkeypatch):
    import aiohttp
    import audit.trail
    import console.auth
    import console.server
    from test_gateway import serve

    path, keys_path = tmp_path / "audit", tmp_path / "keys"
    keys = {name: token_urlsafe() for name in ("viewer", "admin", "alpha", "new")}
    wrong = token_urlsafe()

    def line(role, tenant, key):
        return f"{role} {tenant} {sha256(key.encode()).hexdigest()}\n"
    keys_path.write_text(line("viewer", "-", keys["viewer"]) + line("admin", "-", keys["admin"])
                         + line("operator", "alpha", keys["alpha"]), encoding="utf-8")
    monkeypatch.setenv("OPS_AUDIT_LOG", str(path))
    monkeypatch.setenv("OPS_CONSOLE_KEYS_FILE", str(keys_path))
    monkeypatch.setattr(console.server, "AUTH_RELOAD_SECONDS", 0.03)
    monkeypatch.setattr(audit.trail, "monotonic", lambda: 42)
    cookie_name = console.auth.COOKIE

    async def run():
        async with serve(console.server.create_app()) as url, aiohttp.ClientSession() as client:
            async def call(method, route, key=None, cookie=None, **options):
                headers = {}
                if key:
                    headers["Authorization"] = f"Bearer {key}"
                if cookie:
                    headers["Cookie"] = f"{cookie_name}={cookie}"
                async with client.request(method, url + route, headers=headers, **options) as reply:
                    return reply.status, reply.cookies
            for _ in range(3):
                assert (await call("GET", "/", keys["viewer"]))[0] == 200
            assert len(path.read_text(encoding="utf-8").splitlines()) == 1  # The first use, not every read.
            for _ in range(20):
                assert (await call("GET", "/", wrong))[0] == 401
            assert (await call("GET", "/"))[0] == 401
            assert (await call("GET", "/api/twin/blame", keys["viewer"]))[0] == 403
            assert (await call("GET", "/api/twin/blame", keys["alpha"]))[0] == 403
            _, cookies = await call("POST", "/login", json={"key": keys["admin"]})
            sid = cookies[cookie_name].value
            assert (await call("POST", "/api/state", cookie=sid))[0] == 403
            assert [(await call("POST", "/logout", cookie=sid))[0] for _ in range(2)] == [204, 204]
            async with client.get(url + "/healthz") as reply:
                assert 'console_audit_suppressed_total{reason="invalid"} 19.0' in await reply.text()

            async def replace_keys(text, outcome):
                staged = tmp_path / "staged"
                staged.write_text(text, encoding="utf-8")
                staged.replace(keys_path)
                async with asyncio.timeout(4):
                    while not any(row["action"] == "key_reload" and row["outcome"] == outcome
                                  for row in map(json.loads, path.read_text(encoding="utf-8").splitlines())):
                        await asyncio.sleep(0.02)
            await replace_keys("broken", "failed")
            await replace_keys(line("viewer", "-", keys["new"]), "ok")
    asyncio.run(run())
    contents = path.read_text(encoding="utf-8")
    for key in (*keys.values(), wrong):
        if key in contents or sha256(key.encode()).hexdigest() in contents:
            pytest.fail("Credential material leaked into the audit file", pytrace=False)
    events = [(row["actor"], row["action"], row["outcome"]) for row in map(json.loads, contents.splitlines())]
    assert events.pop(0) == ("viewer", "key_used", "ok")
    assert events[:7] == [
        ("anonymous", "auth_rejected", "invalid"), ("anonymous", "auth_rejected", "missing"),
        ("viewer", "auth_rejected", "role"), ("operator:alpha", "auth_rejected", "tenant"),
        ("admin", "sign_in", "ok"), ("admin", "auth_rejected", "csrf"), ("admin", "sign_out", "ok")]
    assert set(events[7:]) - {("service", "key_added", "ok"), ("service", "key_removed", "ok")} == {
        ("service", "key_reload", "failed"), ("service", "key_reload", "ok")}
    assert all(json.loads(row)["target"] == "console" for row in contents.splitlines())
    assert command(path).returncode == 0


def test_console_stays_up_when_the_audit_file_is_unwritable(tmp_path, monkeypatch):
    import aiohttp
    import console.server
    from test_gateway import serve

    key = token_urlsafe()
    (tmp_path / "keys").write_text(f"viewer - {sha256(key.encode()).hexdigest()}\n", encoding="utf-8")
    monkeypatch.setenv("OPS_CONSOLE_KEYS_FILE", str(tmp_path / "keys"))
    monkeypatch.setenv("OPS_AUDIT_LOG", str(tmp_path / "missing" / "audit"))

    async def run():
        async with serve(console.server.create_app()) as url, aiohttp.ClientSession() as client:
            async with client.post(url + "/login", json={"key": key}) as reply:
                assert reply.status == 200
            async with client.get(url + "/") as reply:
                assert reply.status == 401
            async with client.get(url + "/healthz") as reply:
                assert "console_audit_dropped_total 2.0" in await reply.text()
    asyncio.run(run())
    monkeypatch.setenv("OPS_AUDIT_KEEP", "0")
    with pytest.raises(ValueError, match="OPS_AUDIT_KEEP"):
        console.server.create_app()
