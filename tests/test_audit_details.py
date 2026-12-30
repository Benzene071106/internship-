"""The audit log says who did what: the key, the address, the route and the request, and every change to keys and alerts."""
import asyncio
from hashlib import sha256
import json
from secrets import token_urlsafe

import aiohttp
from aiohttp import web
import pytest
import yaml

from audit.log import verify
import console.auth
import console.server
import gateway.app
from gateway.app import create_app, load_config
from gateway.oidc import Oidc
from incidents.auth import Keys
from incidents.notify import FileChannel, IncidentBook, Notifier, silence_events
from incidents.notify import create_app as create_notifier
from test_gateway import CONFIG, serve, stream_bytes
from test_oidc import identity_provider, jwk, make, settings
from test_oidc import good  # noqa: F401 (a fixture)


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def entry(name, key, **more):
    return {"id": name, "sha256": sha256(key.encode()).hexdigest(), **more}


async def wait_for(path, action):
    async with asyncio.timeout(4):
        while not any(row["action"] == action for row in rows(path)):
            await asyncio.sleep(0.02)


def test_gateway_records_key_address_route_and_request(tmp_path, monkeypatch):
    log = tmp_path / "audit"
    monkeypatch.setenv("OPS_AUDIT_LOG", str(log))
    monkeypatch.setattr(gateway.app, "AUTH_RELOAD_SECONDS", 0.03)
    old, new, spare = (token_urlsafe() for _ in range(3))
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    data.update(auth="required", slos_path=str(CONFIG.with_name("slos.yaml")), log_path=str(tmp_path / "log.jsonl"),
                tenants=[{"name": "alpha", "keys": [entry("old", old), entry("spare", spare)]}])
    path = tmp_path / "gateway.yaml"

    async def answer(request):
        return web.Response(body=b"".join(stream_bytes(False)), content_type="text/event-stream")

    async def run():
        upstream = web.Application()
        upstream.router.add_post("/v1/completions", answer)
        async with serve(upstream) as url:
            data["upstream_url"] = url
            path.write_text(yaml.safe_dump(data), encoding="utf-8")
            async with serve(create_app(load_config(path))) as base, aiohttp.ClientSession() as client:
                async def post(key, **headers):
                    async with client.post(base + "/v1/completions", json={"prompt": "x", "max_tokens": 1},
                                           headers={"Authorization": f"Bearer {key}", **headers}) as reply:
                        return reply.status, reply.headers.get("X-Trace-Id")
                for _ in range(3):
                    assert (await post(old))[0] == 200
                assert (await post(old, **{"X-Group": "beta"}))[0] == 403
                data["tenants"][0]["keys"] = [entry("old", old, revoked_at="2026-01-01T00:00:00+00:00"), entry("new", new)]
                staged = tmp_path / "staged"
                staged.write_text(yaml.safe_dump(data), encoding="utf-8")
                staged.replace(path)
                await wait_for(log, "key_added")
                return await post(old)
    status, request_id = asyncio.run(run())
    assert status == 401 and request_id
    found = rows(log)
    used, = [row for row in found if row["action"] == "key_used"]  # Once an hour, not for every request.
    assert (used["actor"], used["key_id"], used["source"], used["route"]) == ("alpha", "alpha/old", "127.0.0.1", "/v1/completions")
    wrong, revoked = [row for row in found if row["action"] == "auth_rejected"]
    assert (wrong["outcome"], wrong["key_id"]) == ("group_mismatch", "alpha/old")
    assert (revoked["outcome"], revoked["key_id"], revoked["request_id"]) == ("revoked", "alpha/old", request_id)
    assert {(row["action"], row["key_id"]) for row in found if row["action"].startswith("key_") and row["actor"] == "service"
            and row["action"] != "key_reload"} == {("key_revoked", "alpha/old"), ("key_added", "alpha/new"), ("key_removed", "alpha/spare")}
    assert verify(log)[1] == len(found)


@pytest.mark.parametrize("trusted, expected", [("1", "203.0.113.9"), ("", "127.0.0.1")])
def test_console_names_the_person_and_the_address(tmp_path, monkeypatch, trusted, expected):
    """A client's own X-Real-IP counts only behind a proxy that overwrites it."""
    log, path, key, plain = tmp_path / "audit", tmp_path / "keys", token_urlsafe(), token_urlsafe()
    path.write_text(f"operator - {sha256(key.encode()).hexdigest()} name=asha 2099-01-01T00:00:00+00:00\n"
                    f"viewer - {sha256(plain.encode()).hexdigest()}\n", encoding="utf-8")
    monkeypatch.setenv("OPS_AUDIT_LOG", str(log))
    monkeypatch.setenv("OPS_CONSOLE_KEYS_FILE", str(path))
    monkeypatch.setenv("OPS_TRUST_PROXY", trusted)
    monkeypatch.setattr(console.server, "AUTH_RELOAD_SECONDS", 0.03)

    async def run():
        async with serve(console.server.create_app()) as url, aiohttp.ClientSession() as client:
            headers = {"X-Real-IP": "203.0.113.9"}
            async with client.post(url + "/login", json={"key": key}, headers=headers) as reply:
                assert reply.status == 200
            for _ in range(2):
                async with client.get(url + "/", headers={**headers, "Authorization": f"Bearer {key}"}) as reply:
                    assert reply.status == 200
            async with client.get(url + "/api/twin/blame", headers={"Authorization": f"Bearer {plain}", "X-Real-IP": "not an address"}) as reply:
                assert reply.status == 403
                request_id = reply.headers["X-Request-Id"]
            staged = tmp_path / "staged"
            staged.write_text(path.read_text(encoding="utf-8").splitlines()[1] + "\n", encoding="utf-8")
            staged.replace(path)
            await wait_for(log, "key_removed")
            return request_id
    request_id = asyncio.run(run())
    signed_in, used, rejected, *rest = rows(log)
    assert (signed_in["action"], signed_in["actor"], signed_in["key_id"], signed_in["source"]) == ("sign_in", "operator", "asha", expected)
    assert (used["action"], used["key_id"], used["route"]) == ("key_used", "asha", "/")
    assert (rejected["outcome"], rejected["source"], rejected["request_id"]) == ("role", "127.0.0.1", request_id)
    assert [row["key_id"] for row in rest if row["action"] == "key_removed"] == ["asha"]


@pytest.mark.parametrize("extra", ["name=", "name=a name=b", "name=a 2099-01-01"])
def test_a_console_key_name_is_checked(tmp_path, extra):
    path = tmp_path / "keys"
    path.write_text(f"viewer - {'0' * 64} {extra}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        console.auth.read_keys(path)


ALERT = {"alerts": [{"status": "firing", "fingerprint": "f", "labels": {"alertname": "Example", "group": "alpha"}}]}


def test_incident_actions_and_company_sign_in(tmp_path, monkeypatch, good):  # noqa: F811
    """Repudiation: acknowledge or close an incident and deny it. Escalation: do it with a viewer's or a tenant's token."""
    log, key, posts = tmp_path / "audit", token_urlsafe(), token_urlsafe()
    monkeypatch.setenv("OPS_AUDIT_LOG", str(log))
    path = tmp_path / "keys"
    path.write_text(f"asha operator {sha256(key.encode()).hexdigest()}\nam alerts {sha256(posts.encode()).hexdigest()}\n", encoding="utf-8")
    notifier = Notifier([FileChannel(tmp_path / "log")], IncidentBook(postmortems=tmp_path / "pm"))

    def token(**changes):
        return make(good, {"team": "root", "preferred_username": "ravi", **changes})

    async def run():
        async with identity_provider({"keys": [jwk(good, "k1")]}) as jwks_uri:
            app = create_notifier(notifier, Keys(path, notifier.book.registry), Oidc(settings(jwks_uri=jwks_uri)))
            async with serve(app) as url, aiohttp.ClientSession() as client:
                async def call(method, route, value, **options):
                    async with client.request(method, url + route, headers={"Authorization": f"Bearer {value}"}, **options) as reply:
                        return reply.status
                assert await call("POST", "/alerts", token(), json=ALERT) == 403
                assert await call("POST", "/alerts", posts, json=ALERT) == 200
                while not notifier.book.incidents:
                    await asyncio.sleep(0.01)
                incident, = notifier.book.open_incidents()
                target = f"/incidents/{incident.id}"
                assert await call("GET", "/incidents", token(roles=["view"])) == 200
                assert await call("GET", "/incidents", token(team="acme")) == 403  # Incidents show every tenant.
                assert await call("GET", "/incidents", token()[:-4] + "AAAA") == 401
                assert await call("POST", target + "/ack", token(roles=["view"]), json={}) == 403
                assert await call("POST", target + "/ack", token(), json={"who": "somebody else"}) == 200
                assert await call("POST", target + "/resolve", key, json={}) == 200
                return incident
    incident = asyncio.run(run())
    assert [entry["who"] for entry in incident.timeline][-2:] == ["ravi", "asha"]
    acts = [row for row in rows(log) if row["action"].startswith("incident_")]
    assert [(row["actor"], row["action"], row["request_id"], row["source"]) for row in acts] == [
        ("ravi", "incident_ack", incident.id, "127.0.0.1"), ("asha", "incident_resolve", incident.id, "127.0.0.1")]
    assert {row["outcome"] for row in rows(log) if row["action"] == "auth_rejected"} == {"scope", "unknown"}
    assert verify(log)[1] == len(rows(log))


def test_silenced_alerts_are_recorded_once(tmp_path, monkeypatch):
    """Silence an alert in Alertmanager, which has no sign-in and keeps no lasting record."""
    log, listed = tmp_path / "audit", []
    monkeypatch.setenv("OPS_AUDIT_LOG", str(log))
    monkeypatch.setattr("incidents.notify.SILENCE_POLL_S", 0.02)

    def silence(name, state):
        return {"id": name, "createdBy": "ravi", "status": {"state": state}, "endsAt": "2026-12-25T00:00:00Z",
                "matchers": [{"name": "alertname", "value": "GatewayDown", "isEqual": True, "isRegex": False}]}

    async def silences(_):
        return web.json_response(listed)

    async def run():
        alertmanager = web.Application()
        alertmanager.router.add_get("/api/v2/silences", silences)
        notifier = Notifier([FileChannel(tmp_path / "log")], IncidentBook(postmortems=tmp_path / "pm"))
        listed.append(silence("old", "expired"))
        async with serve(alertmanager) as url, serve(create_notifier(notifier, alertmanager_url=url)):
            await asyncio.sleep(0.1)
            listed.append(silence("s1", "active"))
            await wait_for(log, "silence_active")
            await asyncio.sleep(0.1)
            listed[1] = silence("s1", "expired")
            await wait_for(log, "silence_expired")
    asyncio.run(run())
    assert [(row["actor"], row["action"], row["request_id"]) for row in rows(log)] == [
        ("ravi", "silence_active", "s1"), ("ravi", "silence_expired", "s1")]
    assert rows(log)[0]["outcome"] == "alertname=GatewayDown until 2026-12-25T00:00:00Z"
    assert silence_events({}, ["junk", {"id": 5}, {}]) == ({}, [])


def test_old_audit_files_stay_valid_and_unknown_fields_do_not(tmp_path):
    from audit.log import append
    event = dict(actor="a", action="b", target="c", outcome="d")
    append(tmp_path / "log", **event)
    append(tmp_path / "log", **event, key_id="k")
    assert verify(tmp_path / "log")[1] == 2
    with pytest.raises(ValueError):
        append(tmp_path / "log", **event, prompt="secret")
    with pytest.raises(ValueError):
        append(tmp_path / "log", **event, key_id=5)


def test_every_request_can_be_recorded(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from prometheus_client import CollectorRegistry

    from audit.trail import AuditTrail
    request = SimpleNamespace(remote="127.0.0.1", headers={}, match_info=SimpleNamespace(route=SimpleNamespace(resource=None)))

    async def actions(name):
        monkeypatch.setenv("OPS_AUDIT_LOG", str(tmp_path / name))
        trail = AuditTrail("gateway", ("revoked",), CollectorRegistry())
        trail.configure()
        for _ in range(3):
            await trail.used("alpha", "alpha/k", request)
            await trail.record("anonymous", "auth_rejected", "revoked")
        return [row["action"] for row in rows(tmp_path / name)]
    assert asyncio.run(actions("default")) == ["key_used", "auth_rejected"]
    monkeypatch.setenv("OPS_AUDIT_EVERY", "1")
    assert asyncio.run(actions("every")) == ["key_used", "auth_rejected"] * 3
