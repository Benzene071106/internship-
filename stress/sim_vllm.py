"""A stand-in for vLLM that answers as fast as the simulator says a B200 would, to rehearse a test in real time.

    python -m stress.sim_vllm PORT

It uses the step times and the rules of `enginesim`, in real time and with requests that nobody knows in advance. It leaves out
the block size and the prefix cache. What it measures says nothing about a real server.
"""
import asyncio
from collections import deque
import sys
from time import perf_counter

from aiohttp import web

from enginesim import Engine

ENGINE = Engine(kv_tokens=477_504)


class Live:
    def __init__(self, prompt, output):
        self.prompt, self.output, self.made, self.events = prompt, output, 0, asyncio.Queue()
        self.need, self.held = prompt, 0  # Tokens to read before the next one comes out, and tokens in the KV cache.

    @property
    def generating(self):
        return self.held >= self.need


async def steps(waiting, running):
    clock = perf_counter()
    while True:
        generating, preempted = [r for r in running if r.generating], False
        while sum(r.held for r in running) + len(generating) > ENGINE.kv_tokens:  # The one that came last starts again later.
            last = running.pop()
            last.need, last.held, preempted = last.prompt + last.made, 0, True
            waiting.appendleft(last)
            generating = [r for r in running if r.generating]
        budget, free = ENGINE.batch_tokens - len(generating), ENGINE.kv_tokens - sum(r.held for r in running) - len(generating)
        reading = [r for r in running if not r.generating]
        read = 0
        while reading or waiting and not preempted and len(running) < ENGINE.max_num_seqs:
            live = reading.pop(0) if reading else waiting[0]
            size = min(live.need - live.held, budget - read)
            if size <= 0 or size > free:
                break
            if live not in running:
                running.append(waiting.popleft())
            live.held, read, free = live.held + size, read + size, free - size
        if not read and not generating:
            await asyncio.sleep(0.002)
            clock = perf_counter()
            continue
        clock += ENGINE.step_time(read, len(generating), sum(r.held for r in generating))
        await asyncio.sleep(max(0, clock - perf_counter()))
        for r in generating:
            r.held += 1
        for r in [r for r in running if r.generating]:
            r.made += 1
            r.events.put_nowait(r.made)
            if r.made == r.output:
                running.remove(r)


def app():
    waiting, running = deque(), []

    async def engine(_):
        task = asyncio.create_task(steps(waiting, running))
        yield
        task.cancel()

    async def complete(request):
        body = await request.json()
        live = Live(len(body["prompt"]), body["max_tokens"])
        waiting.append(live)
        try:
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            while await live.events.get() < live.output:
                await response.write(b'data: {"choices":[{"index":0,"text":"x"}]}\n\n')
            await response.write(b'data: {"choices":[{"index":0,"text":"x"}]}\n\ndata: {"choices":[],"usage":{"prompt_tokens":%d,"completion_tokens":%d}}\n\n'
                                 b"data: [DONE]\n\n" % (live.prompt, live.output))
            return response
        finally:  # The client went away, or it has everything.
            for queue in (waiting, running):
                if live in queue:
                    queue.remove(live)

    async def metrics(_):
        used = sum(r.held for r in running) / ENGINE.kv_tokens
        return web.Response(text=f"vllm:num_requests_running {len(running)}\nvllm:num_requests_waiting {len(waiting)}\nvllm:kv_cache_usage_perc {used}\n")
    made = web.Application(client_max_size=2 ** 24)
    made.cleanup_ctx.append(engine)
    made.router.add_post("/v1/completions", complete)
    made.router.add_get("/metrics", metrics)
    return made


if __name__ == "__main__":
    web.run_app(app(), host="127.0.0.1", port=int(sys.argv[1]), access_log=None, handler_cancellation=True, print=None)
