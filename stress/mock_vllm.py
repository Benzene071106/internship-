"""A loopback-only synthetic vLLM endpoint for laptop testing."""
import argparse
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json
import random
from urllib.parse import urlsplit

from aiohttp import web


@dataclass(frozen=True)
class Knobs:
    latency: float = 0
    jitter: float = 0
    token_rate: float = 0
    error_rate: float = 0
    disconnect: bool = False
    slow_first: float = 0
    hang: bool = False
    malformed: bool = False


def loopback(url):
    path = urlsplit(url)
    if path.scheme != "http" or path.hostname != "127.0.0.1" or path.username or path.password:
        raise ValueError("Stress endpoints must use http://127.0.0.1")
    return url


def app(knobs=Knobs(), *, fault_for_prompt=None):
    active = 0
    completed = 0
    tokens = 0

    async def health(_):
        return web.Response(text="ok")

    async def metrics(_):
        return web.Response(text=f"vllm:num_requests_running {active}\nvllm:num_requests_waiting 0\n"
                                 f"vllm:request_success_total {completed}\nvllm:generation_tokens_total {tokens}\n"
                                 "vllm:kv_cache_usage_perc 0\n")

    async def generate(request):
        nonlocal active, completed, tokens
        body = await request.json()
        rng = random.Random(body.get("stress_id", 0))
        fault = body.get("stress_fault", "")
        if not fault and fault_for_prompt is not None:
            fault = fault_for_prompt(body.get("prompt"))
        if fault in {"429", "500", "503"} or rng.random() < knobs.error_rate:
            return web.json_response({"error": {"message": "synthetic fault"}},
                                     status=int(fault) if fault.isdecimal() else rng.choice([429, 500, 503]))
        active += 1
        try:
            await asyncio.sleep(max(0, knobs.latency + rng.uniform(-knobs.jitter, knobs.jitter)))
            if knobs.hang or fault == "hang":
                while request.transport and not request.transport.is_closing():
                    await asyncio.sleep(0.05)
                return web.Response(status=503)
            if knobs.slow_first or fault == "slow_first":
                await asyncio.sleep(knobs.slow_first or 2)
            chat = request.path.endswith("/chat/completions")
            count = min(256, max(1, int(body.get("max_tokens", 8))))
            if not body.get("stream"):
                choice = {"message": {"role": "assistant", "content": "x" * count}} if chat else {"text": "x" * count}
                completed += 1
                tokens += count
                return web.json_response({"choices": [{"index": 0, **choice}],
                                          "usage": {"prompt_tokens": 8, "completion_tokens": count}})
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            eol = b"\r\r" if fault == "cr-only" else b"\n\n"

            async def send(event):
                await response.write(b"data: " + json.dumps(event).encode() + eol)

            fixture_events = {
                "empty-text": [{"choices": [{"text": ""}]}],
                "usage-only": [{"choices": [], "usage": {"completion_tokens": 0}}],
                "nontext-choice": [{"choices": [{"token_ids": [7]}]}],
                "malformed-event": [[]],
                "malformed-choice": [{"choices": [7]}],
                "nonstring-text": [{"choices": [{"text": 7}]}],
                "malformed-usage": [{"usage": {"completion_tokens": []}}],
                "stream-error": [{"error": {"message": "synthetic fault"}}],
                "missing-done": [{"choices": [{"text": "partial"}]}],
            }
            if fault == "multiline-sse":
                await response.write(b'data: {"choices":\ndata: [{"text":"x"}]}\n\n')
            elif fault in fixture_events:
                for event in fixture_events[fault]:
                    await send(event)
                if fault == "missing-done":
                    return response
            elif fault != "empty-done":
                if fault == "empty-first":
                    await send({"choices": [{"text": ""}]})
                for seq in range(count):
                    choice = {"delta": {"content": "x"}} if chat else {"text": "x"}
                    await send({"choices": [{"index": 0, **choice}]})
                    tokens += 1
                    if seq == 0:
                        if knobs.disconnect or fault == "disconnect":
                            request.transport.abort()
                            return response
                        if knobs.malformed or fault == "malformed":
                            await response.write(b"data: invalid-json" + eol)
                    if knobs.token_rate:
                        await asyncio.sleep(1 / knobs.token_rate)
                await send({"choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": count}})
            await response.write(b"data: [DONE]" + eol)
            completed += 1
            return response
        except ConnectionError:
            return web.Response(status=499)
        finally:
            active -= 1

    result = web.Application()
    result.router.add_get("/health", health)
    result.router.add_get("/metrics", metrics)
    result.router.add_post("/v1/completions", generate)
    result.router.add_post("/v1/chat/completions", generate)
    return result


@asynccontextmanager
async def serve(application):
    runner = web.AppRunner(application, access_log=None, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        yield f"http://127.0.0.1:{runner.addresses[0][1]}"
    finally:
        await runner.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    for key in ("latency", "jitter", "token-rate", "error-rate", "slow-first"):
        parser.add_argument("--" + key, type=float, default=0)
    for key in ("disconnect", "hang", "malformed"):
        parser.add_argument("--" + key, action="store_true")
    args = vars(parser.parse_args())
    port = args.pop("port")
    web.run_app(app(Knobs(**args)), host="127.0.0.1", port=port, handler_cancellation=True)


if __name__ == "__main__":
    main()
