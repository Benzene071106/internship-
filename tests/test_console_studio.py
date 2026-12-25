import asyncio
import json

import aiohttp
import pytest

import console.server as console
import console.studio as studio
from enginesim import Engine
from tests.test_console_auth import authorization, config  # noqa: F401 (fixture)
from tests.test_gateway import serve
from tests.test_model_lifecycle import traffic
from tests.test_policy_changes import GATEWAY, SLOS
from twinloop.audit import SQLiteAuditStore
from twinloop.models import faster_or_slower
from twinloop.policy_changes import read_settings
from twinloop.studio import watch

SCENARIO = {"teams": {"quiet": {"prompt": 512, "output": 128, "rate_per_s": 2.0, "ttft_p95_s": 5.0},
                      "CSE": {"prompt": 1024, "output": 256, "rate_per_s": 12.0}},
            "policies": {"cap 40": {"group_limits": {"CSE": 40}}}}


@pytest.fixture
def setup(config, tmp_path, monkeypatch):  # noqa: F811
    (tmp_path / "slos.yaml").write_text(SLOS, encoding="utf-8")
    (tmp_path / "gateway.yaml").write_text(GATEWAY, encoding="utf-8")
    monkeypatch.setenv("CONSOLE_AUDIT", str(tmp_path / "audit.sqlite"))
    monkeypatch.setenv("CONSOLE_GATEWAY_CONFIG", str(tmp_path / "gateway.yaml"))
    console.whatif_history.cache_clear()
    yield config[0], tmp_path
    console.whatif_history.cache_clear()


def talk(steps):
    async def run():
        async with serve(console.create_app()) as url, aiohttp.ClientSession() as client:
            async def call(method, path, key, body=None, **options):
                async with client.request(method, url + path, headers=authorization(key) if key else {}, json=body, **options) as reply:
                    text = await reply.text()
                    return reply.status, json.loads(text) if reply.content_type == "application/json" else text
            await steps(call, url, client)
    asyncio.run(run())


def test_compare_shows_today_next_to_the_new_policy(setup):
    keys, _ = setup

    async def steps(call, url, client):
        status, found = await call("GET", "/api/studio/compare", keys["operator"], params={"scenario": json.dumps(SCENARIO)})
        assert status == 200 and found["kind"] == "MODELED" and found["best"] == "cap 40"
        assert {r["policy"]["name"] for r in found["policies"]} == {"today", "cap 40"}
        today = next(r for r in found["policies"] if r["policy"]["name"] == "today")
        assert today["policy"]["group_limits"] == {"CSE": 64}  # read from the Gateway's file
        assert found["model"]["state"] == "NOT_ENOUGH_DATA"
    talk(steps)


def test_a_change_is_proposed_by_one_and_approved_by_another(setup):
    keys, folder = setup

    async def steps(call, url, client):
        status, found = await call("POST", "/api/studio/propose", keys["operator"], {**SCENARIO, "policy": "cap 40"})
        assert status == 200 and found["change"] == 1
        assert (await call("POST", "/api/studio/decide", keys["operator"], {"change": 1, "approve": True}))[0] == 403
        assert (await call("POST", "/api/studio/decide", keys["admin"], {"change": 1, "approve": True}))[0] == 200
        change, = (await call("GET", "/api/studio", keys["operator"]))[1]["changes"]
        assert change["state"] == "APPROVED" and change["report"]["verdict"] == "PASS (provisional)"
        assert change["steps"][0]["by"] != change["steps"][1]["by"]
        # The Console never writes the Gateway's file. That stays a step on the Gateway's own host.
        assert (folder / "gateway.yaml").read_text(encoding="utf-8") == GATEWAY
    talk(steps)


def test_an_admin_cannot_approve_an_own_proposal(setup):
    keys, _ = setup

    async def steps(call, url, client):
        assert (await call("POST", "/api/studio/propose", keys["admin"], {**SCENARIO, "policy": "cap 40"}))[0] == 200
        status, text = await call("POST", "/api/studio/decide", keys["admin"], {"change": 1, "approve": True})
        assert status == 400 and "someone else" in text
    talk(steps)


def test_viewers_and_team_keys_stay_out(setup):
    keys, _ = setup

    async def steps(call, url, client):
        for name in ("viewer", "tenant"):
            for method, path in (("GET", "/api/studio"), ("GET", "/api/studio/compare"), ("POST", "/api/studio/propose"),
                                 ("POST", "/api/studio/decide")):
                assert (await call(method, path, keys[name], {} if method == "POST" else None))[0] == 403, (name, path)
        for path in ("/api/studio", "/api/studio/compare"):
            assert (await call("GET", path, None))[0] == 401
    talk(steps)


def test_a_browser_session_needs_its_token_to_propose(setup):
    keys, _ = setup

    async def steps(call, url, client):
        async with client.post(url + "/login", json={"key": keys["operator"]}) as reply:
            cookie = {"Cookie": f"__Host-console_session={reply.cookies['__Host-console_session'].value}"}
        async with client.get(url + "/api/studio", headers=cookie) as reply:
            token = (await reply.json())["csrf"]
        body = {**SCENARIO, "policy": "cap 40"}
        async with client.post(url + "/api/studio/propose", headers=cookie, json=body) as reply:
            assert reply.status == 403
        async with client.post(url + "/api/studio/propose", headers={**cookie, "X-CSRF-Token": token}, json=body) as reply:
            assert reply.status == 200
        assert "csrf" not in (await call("GET", "/api/studio", keys["operator"]))[1]
    talk(steps)


@pytest.mark.parametrize("body", [None, [], {}, {"teams": {}}, {**SCENARIO, "policy": "other"}, {**SCENARIO, "extra": 1},
                                  {"teams": {str(i): SCENARIO["teams"]["CSE"] for i in range(9)}, "policies": {"p": {}}, "policy": "p"},
                                  {**SCENARIO, "policies": {"p": {"auth": "off"}}, "policy": "p"}])
def test_a_wrong_request_is_a_400(setup, body):
    keys, _ = setup

    async def steps(call, url, client):
        assert (await call("POST", "/api/studio/propose", keys["operator"], body))[0] == 400
        assert (await call("GET", "/api/studio/compare", keys["operator"], params={"scenario": json.dumps(body)}))[0] == (
            200 if isinstance(body, dict) and body.get("policy") == "other" else 400)
    talk(steps)


@pytest.mark.parametrize("body", [{}, {"change": "1", "approve": True}, {"change": 1}, {"change": 1, "approve": "yes"}, {"change": True, "approve": True},
                                  {"change": 99, "approve": True}, {"change": 99, "approve": True, "reason": 5}])
def test_a_wrong_decision_is_a_400(setup, body):
    keys, _ = setup

    async def steps(call, url, client):
        assert (await call("POST", "/api/studio/decide", keys["admin"], body))[0] == 400
    talk(steps)


def test_one_simulation_at_a_time(setup, monkeypatch):
    keys, _ = setup
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(*args):
        started.set()
        await release.wait()
        return {}
    monkeypatch.setattr(studio, "simulated", slow)

    async def steps(call, url, client):
        first = asyncio.create_task(call("GET", "/api/studio/compare", keys["operator"], params={"scenario": json.dumps(SCENARIO)}))
        await started.wait()
        assert (await call("GET", "/api/studio/compare", keys["admin"], params={"scenario": json.dumps(SCENARIO)}))[0] == 429
        release.set()
        assert (await first)[0] == 200
    talk(steps)


def test_without_a_gateway_file_nothing_can_be_proposed(setup, monkeypatch):
    keys, _ = setup
    monkeypatch.delenv("CONSOLE_GATEWAY_CONFIG")

    async def steps(call, url, client):
        assert (await call("GET", "/api/studio", keys["operator"]))[1]["can_propose"] is False
        assert (await call("GET", "/api/studio/compare", keys["operator"], params={"scenario": json.dumps(SCENARIO)}))[0] == 200
        assert (await call("POST", "/api/studio/propose", keys["operator"], {**SCENARIO, "policy": "cap 40"}))[0] == 400
    talk(steps)


def test_a_drifted_model_is_shown_and_gives_no_numbers(setup):
    keys, folder = setup
    models = studio.server_model()
    watch(models, traffic(faster_or_slower(Engine(), 1.8), rate=3.0, bursts=12), "asha", folder, window_s=20.0, min_requests=20)

    async def steps(call, url, client):
        assert (await call("GET", "/api/studio", keys["operator"]))[1]["model"]["state"] == "DRIFT"
        found = (await call("GET", "/api/studio/compare", keys["operator"], params={"scenario": json.dumps(SCENARIO)}))[1]
        assert {r["verdict"] for r in found["policies"]} == {"UNKNOWN"}
    talk(steps)
