"""Run the production gateway and the loopback benchmark mock inside the demo network."""
import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
import logging
import os
from pathlib import Path
import sys
from time import perf_counter

import aiohttp
from aiohttp import web
from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from gateway.app import create_app, load_config
from gateway.tracing import setup_from_env
from stress.mock_vllm import Knobs, app as mock_app


MODEL = "demo-vllm"
VLLM = "http://127.0.0.1:8000"
GATEWAY = "http://127.0.0.1:8001"
# Demo fault: only the mock ChatGPT Conversation requests slow down.
SLOW_GROUP = "ChatGPT-Conversation log"
FAULT_SECONDS = 120
CYCLE_SECONDS = 600
PROFILES = {"ChatGPT-API log": (0.12, 1), SLOW_GROUP: (0.12, 4),
            "GPT-4-API log": (0.32, 2), "GPT-4-Conversation log": (0.7, 3)}


def upstream():
    started_at = perf_counter()
    registry = CollectorRegistry()
    prompt_total = Counter("vllm:prompt_tokens_total", "Synthetic prompt tokens", ["model_name"], registry=registry)
    generation_total = Counter("vllm:generation_tokens_total", "Synthetic output tokens", ["model_name"], registry=registry)
    e2e = Histogram("vllm:e2e_request_latency_seconds", "Mock request duration", ["model_name"], registry=registry)
    application = mock_app(Knobs(token_rate=25))

    @web.middleware
    async def metrics(request, handler):
        if request.path == "/metrics":
            original = await handler(request)
            stock = "".join(f'{key}{{model_name="{MODEL}"}} {value}\n'
                            for key, value in (line.split() for line in original.text.splitlines()))
            return web.Response(body=generate_latest(registry) + stock.encode(), content_type="text/plain")
        if request.path != "/v1/completions":
            return await handler(request)
        started = perf_counter()
        payload = await request.json()
        group = payload.get("prompt")
        delay, _ = PROFILES.get(group, (0.0, 0))
        if group == SLOW_GROUP and (started - started_at) % CYCLE_SECONDS < FAULT_SECONDS:
            delay = 3.2
        await asyncio.sleep(delay)
        response = await handler(request)
        if response.status == 200:
            prompt_total.labels(MODEL).inc(8)
            generation_total.labels(MODEL).inc(payload["max_tokens"])
            e2e.labels(MODEL).observe(perf_counter() - started)
        return response

    application.middlewares.append(metrics)
    return application


async def listen(stack, application, port, access_log=None):
    runner = web.AppRunner(application, access_log=access_log)
    await runner.setup()
    stack.push_async_callback(runner.cleanup)
    await web.TCPSite(runner, "0.0.0.0", port).start()


async def drive(client, group, slot):
    payload = {"model": MODEL, "prompt": group, "stream": True, "max_tokens": 12}
    await asyncio.sleep(slot * 0.35)
    while True:
        async with client.post(GATEWAY + "/v1/completions", json=payload, headers={"X-Group": group}) as response:
            response.raise_for_status()
            await response.read()
        await asyncio.sleep(0.15 + slot * 0.05)


async def main():
    setup_from_env()
    config = replace(load_config(ROOT / "configs/gateway.yaml"), upstream_url=VLLM,
                     log_path=Path(os.environ.get("DEMO_GATEWAY_LOG", os.devnull)), port=8001)
    async with AsyncExitStack() as stack:
        mock_access_log = None
        if log_path := os.environ.get("DEMO_MOCK_LOG"):
            mock_access_log = logging.getLogger("demo.mock.access")
            mock_access_log.setLevel(logging.INFO)
            mock_access_log.propagate = False
            for handler in (logging.FileHandler(log_path, encoding="utf-8"), logging.StreamHandler(sys.stdout)):
                mock_access_log.addHandler(handler)
                stack.callback(handler.close)
                stack.callback(mock_access_log.removeHandler, handler)
        await listen(stack, upstream(), 8000, mock_access_log)
        await listen(stack, create_app(config), 8001)
        async with aiohttp.ClientSession() as client:
            await asyncio.gather(*(drive(client, group, slot) for group, (_, slots) in PROFILES.items() for slot in range(slots)))


if __name__ == "__main__":
    asyncio.run(main())
