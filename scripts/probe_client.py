"""What the GPU probes share: one request, the two ways to send many, and a stand-in for vLLM to rehearse against."""
import asyncio
from collections import deque
from contextlib import asynccontextmanager
import json
import random
import re
from time import perf_counter
from uuid import uuid4

import aiohttp
from aiohttp import web

from b200.loadtest import poisson_schedule
from enginesim import Engine
from stress.mock_vllm import serve

LO, HI = 1000, 30000  # token ids, as in b200/loadtest.py
CACHE_COUNTER = re.compile(r"^vllm:prefix_cache_(queries|hits)(?:_total)?(?:\{[^}]*\})?\s+(\S+)", re.MULTILINE)


def tokens(rng, count):
    return [rng.randint(LO, HI) for _ in range(count)]


def session():
    """A new connection for each request. vLLM closes a connection that was idle for 5 s, and a request sent on it at that moment fails."""
    return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=600), connector=aiohttp.TCPConnector(limit=0, force_close=True))


async def together(coroutines):
    """asyncio.gather, but when one fails the others are stopped before the error goes on, so they do not load the next cell."""
    tasks = [asyncio.create_task(coroutine) for coroutine in coroutines]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def read_answer(content, start, output):
    """Returns (TTFT, mean time between tokens or None). A token counts even if its text is empty: half a character, or a special token."""
    first = last = count = None
    async for line in content:
        data = line.removeprefix(b"data:").strip()
        if not line.startswith(b"data:"):
            continue
        if data == b"[DONE]":
            break
        event = json.loads(data)
        if "error" in event:
            raise RuntimeError(f"vLLM sent an error: {event['error']}")
        if event.get("choices"):
            last = perf_counter()
            first = first or last
        count = (event.get("usage") or {}).get("completion_tokens", count)
    if first is None:
        raise RuntimeError("the answer held no token")
    if count != output:
        raise RuntimeError(f"the answer held {count} tokens, not {output}")
    return first - start, (last - first) / (output - 1) if output > 1 else None


async def ask(http, base, model, prompt, output, salt, start=None):
    """One request with exactly `output` tokens. Returns (TTFT, mean time between tokens or None) in seconds."""
    body = {"model": model, "prompt": prompt, "max_tokens": output, "min_tokens": output, "ignore_eos": True, "temperature": 0.0,
            "stream": True, "stream_options": {"include_usage": True}, "cache_salt": salt}
    async with http.post(base + "/v1/completions", json=body) as response:
        response.raise_for_status()
        start = perf_counter() if start is None else start
        return await read_answer(response.content, start, output)


def arrivals(rate, duration, seed):
    return [offset for offset, _ in poisson_schedule(rate, duration, seed)]


async def open_loop(http, base, model, times, prompts, output, salt):
    """Send each prompt at its own time, whatever the server does. TTFT counts from the planned time."""
    zero = perf_counter() + 0.2

    async def one(offset, prompt):
        await asyncio.sleep(max(0, zero + offset - perf_counter()))
        return (await ask(http, base, model, prompt, output, salt, zero + offset))[0]
    return await together(one(*pair) for pair in zip(times, prompts, strict=True))


async def closed_loop(http, base, model, clients, prompt_tokens, output, duration, seed):
    """`clients` start together and each sends its next request when the last one is done, as in b200/loadtest.py."""
    rng, salt = random.Random(seed), uuid4().hex
    pool = [tokens(rng, prompt_tokens) for _ in range(64)]
    stop, ttfts = perf_counter() + duration, []

    async def client():
        while perf_counter() < stop:
            # A new first token makes every cached block of the prompt useless.
            ttfts.append((await ask(http, base, model, [rng.randint(LO, HI)] + rng.choice(pool)[1:], output, salt))[0])
    await together(client() for _ in range(clients))
    return ttfts


async def cache_counters(http, base):
    """Prompt tokens looked up in the prefix cache and found there, since the server started."""
    async with http.get(base + "/metrics") as response:
        response.raise_for_status()
        totals = {"queries": 0.0, "hits": 0.0}
        found = CACHE_COUNTER.findall(await response.text())
    if {name for name, _ in found} != set(totals):
        raise RuntimeError("vLLM does not report its prefix cache counters")
    for name, value in found:
        totals[name] += float(value)
    return totals["queries"], totals["hits"]


@asynccontextmanager
async def stand_in(engine=Engine(), speed=1.0):
    """A fake vLLM: batches requests into steps, keeps a prefix cache per salt, and takes `engine.step_time` / speed for a step.

    It has no memory limit. It shows that a probe works, never that a prediction is right: its steps cost what we predict."""
    waiting, running, cache, arrived = deque(), [], set(), asyncio.Event()
    counters = {"queries": 0, "hits": 0}

    async def steps():
        due = perf_counter()
        while True:
            if not waiting and not running:
                arrived.clear()
                await arrived.wait()
                due = perf_counter()
            budget, read, context = engine.batch_tokens - len(running), 0, sum(r["context"] for r in running)
            ready = []
            while waiting and budget > 0:
                request = waiting[0]
                size = min(request["left"], budget)
                request["left"] -= size
                budget, read = budget - size, read + size
                if request["left"]:
                    break
                ready.append(waiting.popleft())
            due += engine.step_time(read, len(running), context) / speed
            await asyncio.sleep(max(0, due - perf_counter()))
            running.extend(ready)
            for request in list(running):
                request["context"] += 1
                request["out"] += 1
                request["first"].set()
                if request["out"] >= request["output"]:
                    running.remove(request)
                    request["done"].set()

    async def generate(http_request):
        body = await http_request.json()
        prompt, salt = body["prompt"], body["cache_salt"]
        blocks = [hash((salt, tuple(prompt[:end]))) for end in range(16, len(prompt), 16)]
        hits = next((i for i, block in enumerate(blocks) if block not in cache), len(blocks)) * 16
        cache.update(blocks)
        counters["queries"] += len(prompt)
        counters["hits"] += hits
        request = {"left": len(prompt) - hits, "context": len(prompt), "out": 0, "output": body["max_tokens"],
                   "first": asyncio.Event(), "done": asyncio.Event()}
        waiting.append(request)
        arrived.set()
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(http_request)
        await request["first"].wait()
        await response.write(b'data: {"choices":[{"text":"x"}]}\n\n')
        await request["done"].wait()
        if request["output"] > 1:
            await response.write(b'data: {"choices":[{"text":"x"}]}\n\n')
        usage = json.dumps({"choices": [], "usage": {"completion_tokens": request["output"]}})
        await response.write(f"data: {usage}\n\ndata: [DONE]\n\n".encode())
        return response

    async def metrics(_):
        return web.Response(text="".join(f'vllm:prefix_cache_{name}_total{{engine="0"}} {value}\n' for name, value in counters.items()))

    app = web.Application()
    app.router.add_post("/v1/completions", generate)
    app.router.add_get("/metrics", metrics)
    async with serve(app) as base:
        task = asyncio.create_task(steps())
        try:
            yield base
        finally:
            task.cancel()
