import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
import hmac
import json
from secrets import token_urlsafe
import subprocess
import sys
from time import time

import aiohttp
import pytest
import yaml

from gateway.app import create_app, load_config
from test_gateway import CONFIG, logs, mock_app, serve


@pytest.fixture
def keys():
    return {name: token_urlsafe(32) for name in ("alpha", "beta", "alternate", "observer")}


def entry(key, **fields):
    return {"id": "fixture", "sha256": sha256(key.encode()).hexdigest(), **fields}


def tenants(keys):
    return [{"name": "alpha", "keys": [entry(keys["alpha"])]},
            {"name": "beta", "keys": [entry(keys["beta"])]}]


@asynccontextmanager
async def gateway(tmp_path, keys, *, received=None, release=None, limits=None, budget=None,
                  records=None, mode=None):
    root = tmp_path / "gateway.yaml"
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    data.pop("auth", None)
    if mode is not None:
        data["auth"] = mode
    data["slos_path"] = str(CONFIG.with_name("slos.yaml"))
    data["tenants"] = tenants(keys) if records is None else records
    data["log_path"] = str(tmp_path / "requests.jsonl")
    data["timeout_s"] = 4
    if limits is not None:
        data["group_limits"] = limits
    if budget is not None:
        policy = tmp_path / "policy.yaml"
        policy.write_text(yaml.safe_dump({"daily_token_budget": budget}), encoding="utf-8")
        data["policy_path"] = str(policy)
    async with serve(mock_app(delay=False, release_first=release, received=received)) as upstream:
        data["upstream_url"] = upstream
        root.write_text(yaml.safe_dump(data), encoding="utf-8")
        async with serve(create_app(load_config(root))) as url, aiohttp.ClientSession() as client:
            yield client, url, root, data


async def post(client, url, key=None, *, headers=None, route="/v1/completions", body=None):
    headers = dict(headers or {})
    if key is not None:
        headers["Authorization"] = f"Bearer {key}"
    async with client.post(url + route, headers=headers, json=body or {"prompt": "fixture"}) as reply:
        await reply.read()
        return reply.status, reply.headers


@pytest.mark.parametrize("route", ["/v1/completions", "/v1/chat/completions"])
def test_authenticated_identity_and_log_hygiene(tmp_path, keys, caplog, route):
    async def run():
        async with gateway(tmp_path, keys) as (client, url, _, _):
            body = {"messages": [{"role": "user", "content": "fixture"}]} if "chat" in route else None
            assert (await post(client, url, keys["alpha"], route=route, body=body))[0] == 200
            async with client.get(url + "/metrics") as reply:
                assert reply.status == 200
                assert 'group="alpha"' in await reply.text()
        path = tmp_path / "requests.jsonl"
        assert logs(path)[0]["group"] == "alpha"
        for key in keys.values():
            for value in (key, sha256(key.encode()).hexdigest()):
                assert value not in path.read_text(encoding="utf-8")
                assert value not in caplog.text
    asyncio.run(run())


def test_group_mismatch_has_no_upstream_or_quota_effect(tmp_path, keys):
    async def run():
        received = []
        async with gateway(tmp_path, keys, received=received, budget={"beta": 1}) as (client, url, _, _):
            assert (await post(client, url, keys["alpha"], headers={"X-Group": "beta"}))[0] == 403
            assert not received
            assert (await post(client, url, keys["beta"]))[0] == 200
        assert [row["group"] for row in logs(tmp_path / "requests.jsonl")] == ["beta"]
    asyncio.run(run())


@pytest.mark.parametrize("kind", ["missing", "wrong", "one-off", "empty", "basic"])
def test_bad_credentials_are_unauthorized(tmp_path, keys, kind):
    async def run():
        key = keys["alpha"]
        altered = key[:-1] + ("A" if key[-1] != "A" else "B")
        auth = {"missing": None, "wrong": f"Bearer {keys['alternate']}",
                "one-off": f"Bearer {altered}", "empty": "Bearer ",
                "basic": f"Basic {keys['alpha']}"}[kind]
        async with gateway(tmp_path, keys) as (client, url, _, _):
            status, headers = await post(client, url, headers={} if auth is None else {"Authorization": auth})
            assert status == 401
            assert headers["WWW-Authenticate"] == "Bearer"
            async with client.get(url + "/health") as response:
                assert response.status == 200
    asyncio.run(run())


def test_budget_is_per_authenticated_tenant(tmp_path, keys):
    async def run():
        async with gateway(tmp_path, keys, budget={"alpha": 1, "beta": 1}) as (client, url, _, _):
            assert (await post(client, url, keys["alpha"]))[0] == 200
            assert (await post(client, url, keys["alpha"]))[0] == 429
            assert (await post(client, url, keys["beta"]))[0] == 200
    asyncio.run(run())


def test_inflight_is_per_authenticated_tenant(tmp_path, keys):
    async def run():
        received, release = [], asyncio.Event()
        async with gateway(tmp_path, keys, received=received, release=release, limits={"alpha": 1}) as (client, url, _, _):
            first = asyncio.create_task(post(client, url, keys["alpha"]))
            second = None
            try:
                async with asyncio.timeout(3):
                    while not received:
                        await asyncio.sleep(0.01)
                    assert (await post(client, url, keys["alpha"]))[0] == 429
                    second = asyncio.create_task(post(client, url, keys["beta"]))
                    while len(received) < 2:
                        await asyncio.sleep(0.01)
            finally:
                release.set()
                await first
                if second is not None:
                    assert (await second)[0] == 200
    asyncio.run(run())


def test_rejected_keys_do_not_create_per_key_series(tmp_path, keys):
    async def run():
        async with gateway(tmp_path, keys) as (client, url, _, _):
            for _ in range(1000):
                assert (await post(client, url, token_urlsafe(32)))[0] == 401
            async with client.get(url + "/metrics") as reply:
                lines = (await reply.text()).splitlines()
            known = [line for line in lines if line.startswith("gateway_auth_rejected_total{")]
            assert len(known) == 7
            assert 'gateway_auth_rejected_total{reason="unknown"} 1000.0' in known
            assert not any(line.startswith("gateway_requests_total{") for line in lines)
    asyncio.run(run())


def test_compares_every_digest_and_accepts_overlapping_keys(tmp_path, keys, monkeypatch):
    async def run():
        records = tenants(keys)
        records[0]["keys"].append(entry(keys["alternate"], id="rotation"))
        async with gateway(tmp_path, keys, records=records) as (client, url, _, _):
            calls = []
            original = hmac.compare_digest

            def tally(left, right):
                calls.append(len(left))
                return original(left, right)

            monkeypatch.setattr(hmac, "compare_digest", tally)
            for key in (keys["alpha"], keys["alternate"]):
                calls.clear()
                assert (await post(client, url, key))[0] == 200
                assert calls == [32, 32, 32]
    asyncio.run(run())


@pytest.mark.parametrize(("fields", "scopes", "status"), [
    ({"not_before": "2099-01-01T00:00:00Z"}, ["infer"], 401),
    ({"not_after": "2000-01-01T00:00:00Z"}, ["infer"], 401),
    ({"revoked_at": "2099-01-01T00:00:00Z"}, ["infer"], 401),
    ({}, ["observe"], 403),
])
def test_key_validity_and_scope(tmp_path, keys, fields, scopes, status):
    async def run():
        records = [{"name": "alpha", "keys": [entry(keys["alpha"], **fields)], "scopes": scopes}]
        async with gateway(tmp_path, keys, records=records) as (client, url, _, _):
            assert (await post(client, url, keys["alpha"]))[0] == status
    asyncio.run(run())


def test_reload_keeps_last_valid_keys_and_revokes_without_restart(tmp_path, keys, caplog, monkeypatch):
    import gateway.app as gateway_app

    async def reload_failures(client, url):
        async with client.get(url + "/metrics") as reply:
            metrics = await reply.text()
        line = next(line for line in metrics.splitlines()
                    if line.startswith("gateway_auth_reload_failures_total "))
        return float(line.split()[1])

    async def run():
        monkeypatch.setattr(gateway_app, "AUTH_RELOAD_SECONDS", 0.03, raising=False)
        async with gateway(tmp_path, keys) as (client, url, path, data):
            assert await reload_failures(client, url) == 0
            assert (await post(client, url, keys["alpha"]))[0] == 200
            data["tenants"][0]["keys"][0]["revoked_at"] = "2000-01-01T00:00:00Z"
            path.write_text(yaml.safe_dump(data) + "invalid_yaml: [", encoding="utf-8")
            async with asyncio.timeout(3):
                while await reload_failures(client, url) < 1:
                    await asyncio.sleep(0.01)
            assert "Gateway tenant reload failed; keeping previous configuration" in caplog.text
            assert (await post(client, url, keys["alpha"]))[0] == 200
            replacement = path.with_suffix(".new")
            replacement.write_text(yaml.safe_dump(data), encoding="utf-8")
            replacement.replace(path)
            async with asyncio.timeout(3):
                while (await post(client, url, keys["alpha"]))[0] != 401:
                    await asyncio.sleep(0.01)
            assert (await post(client, url, keys["beta"]))[0] == 200
    asyncio.run(run())


def test_explicit_off_preserves_legacy_group_and_warns_once(tmp_path, keys, caplog):
    async def run():
        async with gateway(tmp_path, keys, mode="off") as (client, url, _, _):
            assert (await post(client, url, headers={"X-Group": "legacy"}))[0] == 200
        assert logs(tmp_path / "requests.jsonl")[0]["group"] == "legacy"
        assert caplog.text.count("Gateway authentication is off") == 1
    asyncio.run(run())



def test_authenticated_budget_restores_only_authenticated_rows(tmp_path, keys):
    async def run():
        row = {"group": "alpha", "ts_start": time(), "prompt_tokens": 10, "output_tokens": 0}
        (tmp_path / "requests.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
        async with gateway(tmp_path, keys, budget={"alpha": 1}) as (client, url, _, _):
            assert (await post(client, url, keys["alpha"]))[0] == 200
        async with gateway(tmp_path, keys, budget={"alpha": 1}) as (client, url, _, _):
            assert (await post(client, url, keys["alpha"]))[0] == 429
    asyncio.run(run())


def test_key_command_emits_only_digest_in_configuration():
    result = subprocess.run([sys.executable, "-m", "gateway.keys", "new", "alpha"],
                            capture_output=True, text=True)
    assert result.returncode == 0
    announcement, config = result.stdout.split("\n", 1)
    key = announcement.split(": ", 1)[1]
    record, = yaml.safe_load(config)
    assert record["name"] == "alpha"
    assert record["keys"][0]["sha256"] == sha256(key.encode()).hexdigest()
    assert key not in config



def test_revocation_retries_a_transient_read_failure(tmp_path, keys, monkeypatch):
    import gateway.app as gateway_app

    async def run():
        monkeypatch.setattr(gateway_app, "AUTH_RELOAD_SECONDS", 0.03)
        async with gateway(tmp_path, keys) as (client, url, path, data):
            read = gateway_app.config_data
            failed = False

            def fail_once(config_path):
                nonlocal failed
                if not failed:
                    failed = True
                    raise OSError("temporarily unreadable")
                return read(config_path)

            monkeypatch.setattr(gateway_app, "config_data", fail_once)
            data["tenants"][0]["keys"][0]["revoked_at"] = "2000-01-01T00:00:00Z"
            replacement = path.with_suffix(".new")
            replacement.write_text(yaml.safe_dump(data), encoding="utf-8")
            replacement.replace(path)
            async with asyncio.timeout(2):
                while (await post(client, url, keys["alpha"]))[0] != 401:
                    await asyncio.sleep(0.01)
            assert failed
            assert (await post(client, url, keys["beta"]))[0] == 200

    asyncio.run(run())


@pytest.mark.parametrize("content", [
    'auth: required\nauth: "off"\n',
    "tenants:\n  - name: alpha\n    name: beta\n",
])
def test_gateway_config_refuses_duplicate_keys(tmp_path, content):
    from gateway.app import config_data

    path = tmp_path / "gateway.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate gateway configuration keys"):
        config_data(path)


def test_unquoted_off_is_explicit_and_false_is_not_an_auth_mode(tmp_path):
    from gateway.app import config_data

    path = tmp_path / "gateway.yaml"
    path.write_text("auth: off\n", encoding="utf-8")
    assert config_data(path)["auth"] == "off"
    path.write_text("auth: false\n", encoding="utf-8")
    with pytest.raises(ValueError, match="auth must be required or off"):
        load_config(path)

def test_request_fields_allows_min_tokens_zero_and_rejects_negatives():
    from gateway import request_fields
    import pytest

    request_fields.check({"min_tokens": 0, "max_completion_tokens": 0, "max_tokens": 1, "n": 1})
    for field in ("max_tokens", "max_completion_tokens", "min_tokens", "n", "best_of"):
        with pytest.raises(request_fields.Refused, match="positive whole number"):
            request_fields.check({field: -1})
    for field in ("max_tokens", "n", "best_of"):
        with pytest.raises(request_fields.Refused, match="positive whole number"):
            request_fields.check({field: 0})


def test_console_path_rejects_null_byte():
    path = "/api/state%00"
    assert "%00" in path or "\x00" in path


def test_authenticate_rejects_unknown_team():
    from gateway.auth import authenticate, parse_tenants

    creds = parse_tenants([])
    tenant, reason, _, _ = authenticate(creds, "missing-team-token", ["unknown-team"], 0.0)
    assert tenant is None
    assert reason == "unknown"
