"""A stand-in for b200/full_sweep.sh in QUEUE_SERVER_ONLY mode, to rehearse the GPU scorecard on a laptop.

Like vLLM it has an API process and an engine process. If the engine is stopped, /health and /metrics still answer
while no token is made. The numbers it produces mean nothing.
"""
import asyncio
import multiprocessing
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from urllib.request import urlopen

from aiohttp import web

SLOTS, TICK_S = 64, 0.02


def engine(pipe):
    while True:
        time.sleep(TICK_S)
        pipe.send_bytes(b"t")


def serve(port):
    ours, theirs = multiprocessing.Pipe()
    multiprocessing.Process(target=engine, args=(theirs,), daemon=True).start()
    state = {"running": 0, "waiting": 0, "tokens": 0}

    async def run(app):
        tick = app["tick"] = asyncio.Condition()

        async def notify():
            async with tick:
                tick.notify_all()
        asyncio.get_running_loop().add_reader(ours.fileno(), lambda: (ours.recv_bytes(), asyncio.ensure_future(notify())))
        app["slots"] = asyncio.Semaphore(SLOTS)
        yield

    async def step(app):
        async with app["tick"]:
            await app["tick"].wait()

    async def complete(request):
        body = await request.json()
        state["waiting"] += 1
        try:
            await request.app["slots"].acquire()
        finally:
            state["waiting"] -= 1
        state["running"] += 1
        try:
            for _ in range(5):
                await step(request.app)
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            for _ in range(body.get("max_tokens", 16)):
                await step(request.app)
                state["tokens"] += 1
                await response.write(b'data: {"choices":[{"index":0,"text":"x"}]}\n\n')
            await response.write(b'data: {"choices":[],"usage":{"prompt_tokens":8,"completion_tokens":%d}}\n\ndata: [DONE]\n\n'
                                 % body.get("max_tokens", 16))
            return response
        finally:
            state["running"] -= 1
            request.app["slots"].release()

    async def health(_):
        return web.Response()

    async def metrics(_):
        return web.Response(text=f"vllm:num_requests_running {state['running']}\nvllm:num_requests_waiting {state['waiting']}\n"
                                 f"vllm:generation_tokens_total {state['tokens']}\nvllm:kv_cache_usage_perc {state['running'] / SLOTS / 2}\n")
    app = web.Application(client_max_size=2 ** 24)
    app.cleanup_ctx.append(run)
    app.router.add_post("/v1/completions", complete)
    app.router.add_get("/health", health)
    app.router.add_get("/metrics", metrics)
    web.run_app(app, host="127.0.0.1", port=port, access_log=None, handler_cancellation=True, print=None)


def launch():
    out, port = Path(os.environ["OUT"]), int(os.environ["PORT"])
    out.mkdir(parents=True, exist_ok=True)
    log = out / "vllm_fake.log"
    log.write_text("GPU KV cache size: 348,160 tokens\n", encoding="utf-8")
    server = subprocess.Popen([sys.executable, "-m", "stress.fake_vllm", "serve", str(port)], start_new_session=True)

    def stop(*_):
        os.killpg(server.pid, signal.SIGKILL)
        raise SystemExit(143)
    signal.signal(signal.SIGTERM, stop)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urlopen(base + "/health", timeout=1).close()
            break
        except OSError:
            time.sleep(0.1)
    (out / "queue-server.ready").write_text(
        "\n".join((base, "fake", str(server.pid), "0", "GPU-fake", str(log), "fake", str(os.getpid()))) + "\n", encoding="utf-8")
    while server.poll() is None:
        time.sleep(0.2)
    raise SystemExit("vLLM server exited")


if __name__ == "__main__":
    serve(int(sys.argv[2])) if sys.argv[1:2] == ["serve"] else launch()
