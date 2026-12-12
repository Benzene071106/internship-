import asyncio
from dataclasses import replace
import json
from pathlib import Path

import aiohttp
import pytest

from gateway.app import create_app, load_config
from stress.mock_vllm import app, serve


def exchange(tmp_path, fault, streaming=True):
    async def run():
        async with serve(app()) as upstream:
            config = replace(load_config(Path("configs/gateway.yaml")),
                             upstream_url=upstream, log_path=tmp_path / "requests.jsonl")
            async with serve(create_app(config)) as base, aiohttp.ClientSession() as client:
                async with client.post(base + "/v1/completions",
                                       json={"model": "fixture", "stream": streaming, "stress_fault": fault},
                                       allow_redirects=False) as response:
                    data = await response.read()
                    return response.status, data
    status, data = asyncio.run(run())
    record = json.loads((tmp_path / "requests.jsonl").read_text(encoding="utf-8"))
    return status, data, record


@pytest.mark.xfail(strict=True, reason="GW-ST-01")
def test_done_without_completion_is_not_success(tmp_path):
    _, _, record = exchange(tmp_path, "empty-done")
    assert record["status"] == "error"


@pytest.mark.xfail(strict=True, reason="GW-ST-02")
def test_cr_only_sse_can_be_aggregated(tmp_path):
    status, data, _ = exchange(tmp_path, "cr-only", streaming=False)
    assert status == 200
    assert len(json.loads(data)["choices"][0]["text"]) == 8


@pytest.mark.xfail(strict=True, reason="GW-ST-03")
def test_malformed_event_after_first_token_is_not_success(tmp_path):
    _, _, record = exchange(tmp_path, "malformed")
    assert record["status"] == "error"
