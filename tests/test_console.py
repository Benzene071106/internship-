"""Ops Console API: twin endpoints use the real F1/F2 code; missing sources are reported, not filled in."""
import asyncio
from hashlib import sha256
from secrets import token_urlsafe

import pytest

import aiohttp
from aiohttp import web

from console.server import Prometheus, create_app
from tests.test_gateway import serve


@pytest.fixture(autouse=True)
def console_key(tmp_path, monkeypatch):
    token = token_urlsafe()
    path = tmp_path / "keys"
    path.write_text(f"operator - {sha256(token.encode()).hexdigest()}\n", encoding="utf-8")
    monkeypatch.setenv("OPS_CONSOLE_KEYS_FILE", str(path))
    return {"Authorization": f"Bearer {token}"}


def call(app, path, headers):
    async def run():
        async with serve(app) as url, aiohttp.ClientSession() as client:
            async with client.get(url + path, headers=headers) as response:
                return response.status, await response.json()
    return asyncio.run(run())


def unreachable():
    return create_app(Prometheus("http://127.0.0.1:9"))


def test_state_without_prometheus_reports_not_connected(console_key):
    status, body = call(unreachable(), "/api/state", console_key)
    assert status == 200 and body["reachable"] is False
    assert all(value is None for value in body["now"].values())
    assert body["groups"] == {} and body["alerts"] == []


def test_curves_come_from_the_locked_model_and_measured_sweep(console_key):
    status, body = call(unreachable(), "/api/twin/curves", console_key)
    assert status == 200 and body["model"] == "chunk-log-queue"
    shapes = {c["shape"]: c for c in body["curves"]}
    assert set(shapes) == {"256:64", "256:512", "2048:64", "2048:512"}
    assert all(c["measured"] and c["model"] for c in shapes.values())


def test_whatif_matches_the_ci_gate(console_key):
    _, risky = call(unreachable(), "/api/twin/whatif?prompt=256&output=512&concurrency=64&group=ChatGPT-API%20log", console_key)
    assert risky["verdict"] == "RISKY" and risky["slo_s"] == 3.0
    _, kv = call(unreachable(), "/api/twin/whatif?prompt=2048&output=64&concurrency=256", console_key)
    assert kv["verdict"] == "RISKY" and "KV" in kv["reason"]


def test_whatif_rejects_bad_input(console_key):
    async def run():
        async with serve(unreachable()) as url, aiohttp.ClientSession() as client:
            async with client.get(url + "/api/twin/whatif?prompt=x&output=1&concurrency=1", headers=console_key) as response:
                return response.status
    assert asyncio.run(run()) == 400


def test_state_reads_a_live_prometheus(console_key):
    async def query(request):
        expr = request.query["query"]
        if expr == "up":
            result = [{"metric": {"job": "node"}, "value": [0, "1"]}]
        elif "node_cpu_seconds_total" in expr:
            result = [{"metric": {}, "value": [0, "42.5"]}]
        else:
            result = []
        return web.json_response({"status": "success", "data": {"result": result}})

    async def run():
        fake = web.Application()
        fake.router.add_get("/api/v1/query", query)
        fake.router.add_get("/api/v1/query_range", lambda r: web.json_response({"status": "success", "data": {"result": []}}))
        async with serve(fake) as prom_url:
            async with serve(create_app(Prometheus(prom_url))) as url, aiohttp.ClientSession() as client:
                async with client.get(url + "/api/state", headers=console_key) as response:
                    return await response.json()

    body = asyncio.run(run())
    assert body["reachable"] is True and body["jobs"] == ["node"]
    assert body["now"]["cpu"] == 42.5 and body["now"]["gpu_util"] is None


def test_state_stays_readable_when_prometheus_has_no_number(console_key):
    async def query(request):
        rows = {"values": [[1, "NaN"], [2, "5"]]} if request.path.endswith("range") else {"value": [1, "NaN"]}
        return web.json_response({"status": "success", "data": {"result": [{"metric": {"group": "a"}, **rows}]}})

    async def run():
        prometheus = web.Application()
        prometheus.router.add_get("/api/v1/{name}", query)
        async with serve(prometheus) as url:
            async with serve(create_app(Prometheus(url))) as console, aiohttp.ClientSession() as client:
                async with client.get(console + "/api/state", headers=console_key) as response:
                    return await response.text()
    text = asyncio.run(run())
    assert "NaN" not in text and '"cpu": [[2.0, 5.0]]' in text
