"""Measure gateway overhead on loopback with the load generator, mock and gateway in separate processes."""
import argparse
import asyncio
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import tempfile
from time import perf_counter

import aiohttp
from aiohttp import web


ROOT = Path(__file__).resolve().parents[1]

RAMP = 2.0
WARMUP = 5.0
WINDOW = 10.0
PATH = "/v1/completions"
TOKEN_PREFIX = b'data: {"choices":[{"text":'
DONE = b"data: [DONE]\n\n"
MODEL = "overhead-mock"

def sse(event):
    return b"data: " + json.dumps(event, separators=(",", ":")).encode() + b"\n\n"


TOKEN = sse({"choices": [{"text": "x", "index": 0, "finish_reason": None}],
             "id": "cmpl-mock", "object": "text_completion", "created": 0, "model": MODEL})
FINISH = sse({"choices": [{"text": "", "index": 0, "finish_reason": "stop"}]})


async def healthy(request):
    return web.Response()


def run_mock(port, load):
    interval = load.interval_ms / 1000
    usage = sse({"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": load.tokens,
                                         "total_tokens": 1 + load.tokens}})

    async def complete(request):
        body = await request.json()
        if (body.get("stream") is not True or body.get("max_tokens") != load.tokens
                or body.get("stream_options", {}).get("include_usage") is not True):
            return web.Response(status=400)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        loop = asyncio.get_running_loop()
        start = loop.time()
        for index in range(1, load.tokens + 1):
            await asyncio.sleep(max(0, start + index * interval - loop.time()))
            await response.write(TOKEN)
        await response.write(FINISH + usage + DONE)
        return response

    app = web.Application()
    app.router.add_post(PATH, complete)
    app.router.add_get("/health", healthy)
    web.run_app(app, host="127.0.0.1", port=port, access_log=None,
                handler_cancellation=True, backlog=load.streams * 2)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# The Windows venv launcher can spawn the interpreter as its child.
# Report the interpreter PID for CPU accounting and stop it by closing stdin.
CHILD = """
import os
import runpy
import sys
from threading import Thread

def wait_for_parent():
    sys.stdin.buffer.read(1)
    os._exit(0)

Thread(target=wait_for_parent, daemon=True).start()
print(os.getpid(), flush=True)
mode, target, *args = sys.argv[1:]
sys.argv = [target, *args]
if mode == "module":
    runpy.run_module(target, run_name="__main__", alter_sys=True)
else:
    runpy.run_path(target, run_name="__main__")
"""


@contextmanager
def child(args, log_path):
    env = os.environ.copy()
    env.pop("OPS_API_KEY", None)
    with log_path.open("wb") as log:
        process = subprocess.Popen([sys.executable, "-c", CHILD, *args], cwd=ROOT, env=env,
                                   stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        try:
            yield process
        except Exception:
            if log_path.stat().st_size:
                print(log_path.read_text(encoding="utf-8", errors="replace")[-4000:], file=sys.stderr)
            raise
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def interpreter_pid(log_path):
    with log_path.open(encoding="utf-8") as log:
        return int(log.readline())


def cpu_clock(pid):
    try:
        import psutil
    except ImportError:
        if sys.platform != "linux":
            raise SystemExit("Install psutil in the benchmark environment to measure gateway CPU.")
        ticks_per_second = os.sysconf("SC_CLK_TCK")
        stat = Path(f"/proc/{pid}/stat")

        def read():
            fields = stat.read_text().rsplit(")", 1)[1].split()
            return (int(fields[11]) + int(fields[12])) / ticks_per_second
    else:
        process = psutil.Process(pid)

        def read():
            times = process.cpu_times()
            return times.user + times.system
    return read


async def wait_ready(base, process):
    deadline = perf_counter() + 15
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=0.5)) as client:
        while perf_counter() < deadline and process.poll() is None:
            try:
                async with client.get(base + "/health") as response:
                    if response.status == 200:
                        return
            except (aiohttp.ClientError, TimeoutError):
                pass
            await asyncio.sleep(0.05)
    raise RuntimeError(f"Process {process.pid} did not become healthy at {base}")


async def measure(base, load, timeout, read_cpu=None):
    body = {"model": MODEL, "prompt": "test", "max_tokens": load.tokens, "stream": True,
            "stream_options": {"include_usage": True}}
    ttfts = []
    chunks = 0
    active = peak_active = 0
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=load.streams),
                                   timeout=aiohttp.ClientTimeout(total=timeout)) as client:
        start = perf_counter()
        measure_start = start + WARMUP
        measure_end = measure_start + WINDOW

        async def worker(index):
            nonlocal chunks, active, peak_active
            await asyncio.sleep(max(0, start + index * RAMP / load.streams - perf_counter()))
            while (sent := perf_counter()) < measure_end:
                active += 1
                peak_active = max(peak_active, active)
                received = 0
                done = False
                try:
                    async with client.post(base + PATH, json=body) as response:
                        response.raise_for_status()
                        async for line in response.content:
                            if line.startswith(TOKEN_PREFIX) and b'"text":"x"' in line:
                                now = perf_counter()
                                if not received and sent >= measure_start:
                                    ttfts.append(now - sent)
                                received += 1
                                if measure_start <= now < measure_end:
                                    chunks += 1
                            elif line.rstrip() == b"data: [DONE]":
                                done = True
                finally:
                    active -= 1
                if received != load.tokens or not done:
                    raise RuntimeError(f"Incomplete benchmark stream ({received}/{load.tokens} tokens)")

        workers = asyncio.gather(*(worker(index) for index in range(load.streams)))
        try:
            await asyncio.sleep(max(0, measure_start - perf_counter()))
            cpu_start = read_cpu() if read_cpu else 0
            wall_start = perf_counter()
            active_at_start = active
            await asyncio.sleep(max(0, measure_end - perf_counter()))
            cpu_pct = (read_cpu() - cpu_start) / (perf_counter() - wall_start) * 100 if read_cpu else 0
            await workers
        finally:
            if not workers.done():
                workers.cancel()
                await asyncio.gather(workers, return_exceptions=True)
    if not ttfts:
        raise RuntimeError("No TTFT samples in the measurement window")
    p95 = sorted(ttfts)[math.ceil(len(ttfts) * 0.95) - 1] * 1000
    return p95, chunks / WINDOW, cpu_pct, len(ttfts), active_at_start, peak_active


async def benchmark(load):
    timeout = max(15.0, load.tokens * load.interval_ms / 1000 + 5.0)
    mock_port = free_port()
    mock = f"http://127.0.0.1:{mock_port}"
    with tempfile.TemporaryDirectory(prefix=".gateway-bench-", dir=ROOT) as directory:
        tmp = Path(directory)
        mock_log = tmp / "mock.log"
        mock_args = ["script", str(Path(__file__).resolve()), "--mock-port", str(mock_port),
                     "--streams", str(load.streams), "--tokens", str(load.tokens),
                     "--interval-ms", str(load.interval_ms)]
        with child(mock_args, mock_log) as upstream:
            await wait_ready(mock, upstream)
            port = free_port()
            config = tmp / "gateway.json"
            config.write_text(json.dumps({
                "upstream_url": mock, "port": port, "timeout_s": timeout,
                "slos_path": (ROOT / "configs" / "slos.yaml").as_posix(),
                "log_path": (tmp / "requests.jsonl").as_posix(),
                "buckets": {"ttft": [0.05, 0.1, 1.5, 3.0], "itl": [0.02, 0.05], "e2e": [1.5, 3.0]},
            }), encoding="utf-8")
            gateway = f"http://127.0.0.1:{port}"
            gateway_log = tmp / "gateway.log"
            with child(["module", "gateway", "--config", str(config)], gateway_log) as proxy:
                await wait_ready(gateway, proxy)
                mock_pid = interpreter_pid(mock_log)
                gateway_pid = interpreter_pid(gateway_log)
                print(f"{platform.system()} | client PID {os.getpid()}, mock PID {mock_pid}, gateway PID {gateway_pid}",
                      flush=True)
                print(f"{load.streams} streams, {load.tokens} tokens, {load.interval_ms:g} ms cadence, "
                      f"{WARMUP:.0f} s warmup, {WINDOW:.0f} s measurement", flush=True)
                direct = await measure(mock, load, timeout)
                through = await measure(gateway, load, timeout, cpu_clock(gateway_pid))
    for name, (p95, chunks, _, samples, active, peak) in (("direct", direct), ("gateway", through)):
        print(f"{name}: TTFT p95={p95:.2f} ms, token chunks/s={chunks:.1f}, TTFT samples={samples}, "
              f"active at window start={active}, peak active={peak}")
    print(f"added TTFT p95={through[0] - direct[0]:+.2f} ms")
    print(f"gateway CPU={through[2]:.1f}% of one core")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--streams", type=int, default=512, help="concurrent streams")
    parser.add_argument("--tokens", type=int, default=64, help="output tokens per stream")
    parser.add_argument("--interval-ms", type=float, default=75, help="milliseconds between tokens")
    parser.add_argument("--mock-port", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.streams <= 0 or args.tokens <= 0:
        parser.error("--streams and --tokens must be positive")
    if not math.isfinite(args.interval_ms) or args.interval_ms <= 0:
        parser.error("--interval-ms must be finite and positive")
    if args.mock_port is not None:
        run_mock(args.mock_port, args)
    else:
        asyncio.run(benchmark(args))


if __name__ == "__main__":
    main()
