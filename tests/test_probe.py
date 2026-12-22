import asyncio
from dataclasses import replace

import aiohttp
from aiohttp import web
import pytest

from gateway.app import create_app, load_config
from monitoring.probe import Probe
from stress.scorecard import ROOT, Replica
from test_gateway import logs, serve

CONFIG = load_config(ROOT / "configs/gateway.yaml")


def probe_once(url, **options):
    async def run():
        probe = Probe(url, **options)
        async with aiohttp.ClientSession() as session:
            return await probe.once(session), probe
    return asyncio.run(run())


def test_probe_goes_through_the_gateway_and_stays_out_of_the_slo(tmp_path):
    async def run():
        replica = Replica(1)
        async with serve(replica.app()) as backend:
            config = replace(CONFIG, upstream_url=backend, log_path=tmp_path / "gateway.jsonl")
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as session:
                probe = Probe(gateway, timeout=0.6)
                first = await probe.once(session)
                replica.mode = "hang"
                second = await probe.once(session)
                async with session.get(gateway + "/metrics") as reply:
                    return first, second, probe.ttft._value.get(), await reply.text()
    first, second, ttft, metrics = asyncio.run(run())
    assert (first, second) == ("ok", "timeout") and 0 < ttft < 0.6
    assert 'probe="0"' not in metrics and 'gateway_requests_total{group="probe",probe="1",status="ok"} 1.0' in metrics
    assert logs(tmp_path / "gateway.jsonl")[0]["probe"] == "1"


@pytest.mark.parametrize("status, body, result", [
    (200, b'data: {"choices":[{"index":0,"text":""}]}\n\n', "ok"),  # A special token has no text.
    (200, b'data: {"choices":[]}\n\ndata: [DONE]\n\n', "no_token"),
    (200, b"data: not json\n\n", "invalid"),
    (200, b"", "no_token"),
    (401, b"{}", "http_401"),
    (503, b"{}", "http_503"),
])
def test_results(status, body, result):
    async def run():
        async def answer(_):
            return web.Response(status=status, body=body)
        app = web.Application()
        app.router.add_post("/v1/completions", answer)
        async with serve(app) as url, aiohttp.ClientSession() as session:
            return await Probe(url).once(session)
    assert asyncio.run(run()) == result


def test_unreachable_gateway_and_unreadable_key(tmp_path):
    assert probe_once("http://127.0.0.1:1")[0] == "connection"
    assert probe_once("http://127.0.0.1:1", key_file=tmp_path / "missing")[0] == "invalid"


def test_key_is_read_again_for_every_request(tmp_path):
    key = tmp_path / "key"
    seen = []

    async def run():
        async def answer(request):
            seen.append(request.headers["Authorization"])
            return web.Response(status=503)
        app = web.Application()
        app.router.add_post("/v1/completions", answer)
        async with serve(app) as url, aiohttp.ClientSession() as session:
            probe = Probe(url, key_file=key)
            for value in ("one", "two"):
                key.write_text(value + "\n", encoding="ascii")
                await probe.once(session)
    asyncio.run(run())
    assert seen == ["Bearer one", "Bearer two"]


def test_server_keeps_probing_and_exports_the_result():
    async def run():
        replica = Replica(1)
        async with serve(replica.app()) as backend:
            probe = Probe(backend, interval=0.3, timeout=0.3)
            async with serve(probe.app()) as url, aiohttp.ClientSession() as session:
                async def wait_for(line):
                    for _ in range(100):
                        async with session.get(url + "/metrics") as reply:
                            if line in await reply.text():
                                return True
                        await asyncio.sleep(0.05)
                healthy = await wait_for("synthetic_probe_success 1.0")
                replica.mode = "hang"
                return healthy, await wait_for("synthetic_probe_success 0.0"), await wait_for('result="timeout"')
    assert asyncio.run(run()) == (True, True, True)
