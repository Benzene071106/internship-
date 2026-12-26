import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import replace
import json
import socket

import aiohttp
from aiohttp import web
from prometheus_client.parser import text_string_to_metric_families
import pytest
import yaml

import gateway.app
import gateway.replicas
from gateway.app import create_app, load_config
from gateway.replicas import replica_urls
from test_gateway import CONFIG, logs, serve, stream_bytes


class Replica:
    """A mock vLLM server that counts its requests and can hold, fail or drop them."""
    def __init__(self):
        self.count, self.active, self.peak = 0, 0, 0
        self.gate, self.mode, self.health = None, "ok", 200
        self.connections = set()

    def app(self):
        async def complete(request):
            await request.read()
            self.count += 1
            self.connections.add(request.transport.get_extra_info("peername"))
            self.active += 1
            self.peak = max(self.peak, self.active)
            try:
                if self.gate:
                    await self.gate.wait()
                if self.mode == "drop":
                    request.transport.abort()
                if self.mode == "busy":
                    return web.json_response({"error": "busy"}, status=503)
                response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
                await response.prepare(request)
                for chunk in stream_bytes(False):
                    await response.write(chunk)
                return response
            finally:
                self.active -= 1

        async def health(request):
            return web.Response(status=self.health)
        app = web.Application()
        app.router.add_post("/v1/completions", complete)
        app.router.add_get("/health", health)
        return app


def closed_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@asynccontextmanager
async def running(tmp_path, count=2, dead=0):
    """Yield (post, metrics, replicas, names, url). Dead replicas come first in the list."""
    replicas = [Replica() for _ in range(count)]
    async with aiohttp.ClientSession() as client:
        servers = [serve(replica.app()) for replica in replicas]
        urls = [f"http://127.0.0.1:{closed_port()}" for _ in range(dead)] + [await server.__aenter__() for server in servers]
        config = replace(load_config(CONFIG), upstream_url=urls[0], upstream_urls=tuple(urls), timeout_s=5,
                         log_path=tmp_path / "requests.jsonl")
        try:
            async with serve(create_app(config)) as url:
                async def post():
                    async with client.post(url + "/v1/completions", json={"prompt": "x"}) as reply:
                        await reply.read()
                        return reply.status

                async def metrics():
                    async with client.get(url + "/metrics") as reply:
                        families = text_string_to_metric_families(await reply.text())
                        return {(sample.name, *sorted(sample.labels.values())): sample.value
                                for family in families for sample in family.samples if "replica" in sample.name}
                yield post, metrics, replicas, [item.removeprefix("http://") for item in urls], url
        finally:
            for server in servers:
                await server.__aexit__(None, None, None)


def test_load_spreads_and_the_log_names_the_replica(tmp_path):
    async def run():
        async with running(tmp_path, 3) as (post, metrics, replicas, names, _):
            assert [await post() for _ in range(9)] == [200] * 9
            assert [replica.count for replica in replicas] == [3, 3, 3]
            values = await metrics()
            for name in names:
                assert values["gateway_replica_requests_total", *sorted(("accepted", name))] == 3
                assert values["gateway_replica_inflight", name] == 0 and values["gateway_replica_up", name] == 1
        assert Counter(row["replica"] for row in logs(tmp_path / "requests.jsonl")) == dict.fromkeys(names, 3)
    asyncio.run(run())


def test_new_requests_avoid_the_busy_replica(tmp_path):
    async def run():
        async with running(tmp_path) as (post, _, (slow, fast), _, _):
            slow.gate = asyncio.Event()
            held = asyncio.create_task(post())
            while not slow.active:
                await asyncio.sleep(0.01)
            assert [await post() for _ in range(6)] == [200] * 6
            assert (slow.count, fast.count) == (1, 6)
            slow.gate.set()
            assert await held == 200
    asyncio.run(run())


def test_concurrent_load_is_balanced(tmp_path):
    async def run():
        async with running(tmp_path) as (post, _, replicas, _, _):
            for replica in replicas:
                replica.gate = asyncio.Event()
            tasks = [asyncio.create_task(post()) for _ in range(20)]
            while sum(replica.active for replica in replicas) < 20:
                await asyncio.sleep(0.01)
            assert [replica.active for replica in replicas] == [10, 10]
            for replica in replicas:
                replica.gate.set()
            assert set(await asyncio.gather(*tasks)) == {200}
    asyncio.run(run())


def test_refused_connection_moves_on_then_is_retried_after_the_cooldown(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(gateway.replicas, "monotonic", lambda: clock[0])

    async def run():
        async with running(tmp_path, 1, dead=1) as (post, metrics, (alive,), (dead, name), _):
            assert [await post() for _ in range(5)] == [200] * 5
            assert alive.count == 5
            values = await metrics()
            assert values["gateway_replica_requests_total", *sorted(("refused", dead))] == 1
            assert values["gateway_replica_up", dead] == 0 and values["gateway_replica_up", name] == 1
            clock[0] += gateway.replicas.COOLDOWN_SECONDS + 1
            assert [await post() for _ in range(3)] == [200] * 3
            assert (await metrics())["gateway_replica_requests_total", *sorted(("refused", dead))] == 2
        assert {row["replica"] for row in logs(tmp_path / "requests.jsonl")} == {name}
    asyncio.run(run())


@pytest.mark.parametrize("mode,status", [("drop", 502), ("busy", 503)])
def test_a_request_that_reached_a_replica_is_never_repeated(tmp_path, mode, status):
    async def run():
        async with running(tmp_path) as (post, metrics, (first, second), (name, _), _):
            first.mode = mode
            assert await post() == status
            assert (first.count, second.count) == (1, 0)
            outcome = "failed" if mode == "drop" else "http_error"
            assert (await metrics())["gateway_replica_requests_total", *sorted((outcome, name))] == 1
    asyncio.run(run())


def test_an_idle_connection_is_dropped_before_vllm_closes_it(tmp_path, monkeypatch):
    # vLLM's web server closes a connection after 5 s without a request. One that is reused at that moment gives a 502.
    assert gateway.replicas.KEEPALIVE_SECONDS <= 4
    monkeypatch.setattr(gateway.app, "KEEPALIVE_SECONDS", 0.2)

    async def run():
        async with running(tmp_path, 1) as (post, _, (replica,), *_):
            assert [await post(), await post()] == [200, 200] and len(replica.connections) == 1
            await asyncio.sleep(0.5)
            assert await post() == 200 and len(replica.connections) == 2
    asyncio.run(run())


def test_health_needs_one_live_replica(tmp_path):
    async def run():
        async with running(tmp_path, 2, dead=1) as (post, metrics, replicas, names, url), aiohttp.ClientSession() as client:
            async def health():
                async with client.get(url + "/health") as reply:
                    return reply.status
            assert await health() == 200
            values = await metrics()
            assert [values["gateway_replica_up", name] for name in names] == [0, 1, 1]
            replicas[0].health = 503
            assert await health() == 200
            assert await post() == 200 and replicas[1].count == 1
            replicas[1].health = 503
            assert await health() == 503
            # Every replica is marked down, so requests still try one instead of failing outright.
            assert await post() == 200
    asyncio.run(run())


def test_all_replicas_refusing_is_a_502(tmp_path):
    async def run():
        async with running(tmp_path, 0, dead=2) as (post, metrics, _, names, _):
            assert await post() == 502
            values = await metrics()
            assert [values["gateway_replica_requests_total", *sorted(("refused", name))] for name in names] == [1, 1]
            assert [values["gateway_replica_inflight", name] for name in names] == [0, 0]
    asyncio.run(run())


def test_configuration(tmp_path):
    assert replica_urls({"upstream_url": "http://a:1/"}) == ("http://a:1",)
    assert replica_urls({"upstream_urls": ["http://a:1", "http://b:1/"]}) == ("http://a:1", "http://b:1")
    for data in ({}, {"upstream_url": "http://a:1", "upstream_urls": ["http://b:1"]}, {"upstream_urls": []},
                 {"upstream_urls": "http://a:1"}, {"upstream_urls": ["http://a:1", "http://a:1/"]}, {"upstream_urls": ["a:1"]},
                 {"upstream_urls": [1]}):
        with pytest.raises(ValueError):
            replica_urls(data)
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    del data["upstream_url"]
    data.update(upstream_urls=["http://a:1", "http://b:1"], slos_path=str(CONFIG.with_name("slos.yaml")), auth="off",
                log_path=str(tmp_path / "log"))
    (tmp_path / "gateway.yaml").write_text(json.dumps(data), encoding="utf-8")
    assert load_config(tmp_path / "gateway.yaml").upstream_urls == ("http://a:1", "http://b:1")
    assert load_config(CONFIG).upstream_urls == ()
