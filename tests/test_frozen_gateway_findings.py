"""Frozen-code defects: reproductions only; runtime changes require freeze release."""
import asyncio
import json
from dataclasses import replace
import aiohttp
from aiohttp import web
import pytest
from gateway.sse import Completion, Events
from gateway.app import create_app, load_config
from test_gateway import serve, CONFIG, logs



@pytest.mark.xfail(strict=True, raises=TypeError, reason="GW-01: response mutates tool calls; gateway frozen")
def test_completion_response_is_repeatable_for_tool_calls():
    completion = Completion(True)
    completion.add({"choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": 0, "id": "a", "type": "function", "function": {"name": "f", "arguments": "{}"}}]}}]})
    first = json.dumps(completion.response(), sort_keys=True)
    assert json.dumps(completion.response(), sort_keys=True) == first


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="GW-02: CR-only SSE not parsed; gateway frozen")
def test_sse_accepts_cr_only_line_endings():
    assert list(Events().feed(b'data: {"choices":[]}\r\r')) == [b'{"choices":[]}']


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="GW-03: DONE-only stream logged ok; gateway frozen")
def test_done_without_any_completion_is_not_logged_as_success(tmp_path):
    async def run():
        async def empty(request):
            return web.Response(body=b"data: [DONE]\n\n", content_type="text/event-stream")
        app = web.Application()
        app.router.add_post("/v1/completions", empty)
        path = tmp_path / "gateway.jsonl"
        async with serve(app) as upstream:
            config = replace(load_config(CONFIG), upstream_url=upstream, log_path=path)
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as client:
                async with client.post(gateway + "/v1/completions", json={"stream": True}) as response:
                    await response.read()
        assert logs(path)[-1]["status"] == "error"
    asyncio.run(run())
