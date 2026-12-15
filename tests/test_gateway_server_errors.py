"""gateway_server_errors_total counts HTTP 5xx only: not 429 rejections, not client errors."""
import asyncio
from dataclasses import replace

import aiohttp
from prometheus_client.parser import text_string_to_metric_families

from gateway.app import create_app, load_config
from tests.test_gateway import CONFIG, mock_app, serve


def server_errors(text):
    return {(s.labels["group"], s.labels["code"]): s.value for f in text_string_to_metric_families(text)
            for s in f.samples if s.name == "gateway_server_errors_total"}


def test_counts_5xx_and_ignores_429_and_400(tmp_path):
    async def run():
        release = asyncio.Event()
        async with serve(mock_app(delay=False, release_first=release)) as upstream:
            config = replace(load_config(CONFIG), upstream_url=upstream, timeout_s=2,
                             log_path=tmp_path / "r.jsonl", group_limits={"capped": 1})
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as client:
                async def post(body, group):
                    async with client.post(gateway + "/v1/completions", json=body,
                                           headers={"X-Group": group}) as response:
                        await response.read()
                        return response.status

                assert await post({"model": "error"}, "lab") == 500          # upstream 5xx
                held = asyncio.create_task(post({"model": "test-model"}, "capped"))
                await asyncio.sleep(0.2)
                assert await post({"model": "test-model"}, "capped") == 429  # cap rejection
                release.set()
                assert await held == 200
                assert await post("not an object", "lab") == 400             # client error
                async with client.get(gateway + "/metrics") as response:
                    return server_errors(await response.text())

    assert asyncio.run(run()) == {("lab", "500"): 1.0}


def test_timeout_counts_as_504(tmp_path):
    async def run():
        async with serve(mock_app(delay=False)) as upstream:
            config = replace(load_config(CONFIG), upstream_url=upstream, timeout_s=0.05,
                             log_path=tmp_path / "r.jsonl")
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as client:
                async with client.post(gateway + "/v1/completions", json={"model": "timeout"},
                                       headers={"X-Group": "lab"}) as response:
                    assert response.status == 504
                async with client.get(gateway + "/metrics") as response:
                    return server_errors(await response.text())

    assert asyncio.run(run()) == {("lab", "504"): 1.0}
