"""Measure gateway overhead on loopback with the load generator, mock and gateway in separate processes."""
import argparse
import asyncio
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import platform
import random
import socket
import subprocess
import sys
import tempfile
from time import perf_counter

import aiohttp
from aiohttp import web

if __package__:
    from .gateway_results import percentile, result_row, save_results, show_table
else:
    from gateway_results import percentile, result_row, save_results, show_table


ROOT = Path(__file__).resolve().parents[1]

RAMP = 2.0
WARMUP = 5.0
WINDOW = 10.0
PATH = "/v1/completions"
DONE = b"data: [DONE]\n\n"
MODEL = "overhead-mock"

def sse(event):
    return b"data: " + json.dumps(event, separators=(",", ":")).encode() + b"\n\n"


TOKEN_CHUNKS = {
    count: sse({"choices": [{"text": "x" * count, "index": 0, "finish_reason": None}],
                "id": "cmpl-mock", "object": "text_completion", "created": 0, "model": MODEL})
    for count in range(1, 5)
}
TOKEN_LINES = {chunk.splitlines(keepends=True)[0]: count for count, chunk in TOKEN_CHUNKS.items()}
FINISH = sse({"choices": [{"text": "", "index": 0, "finish_reason": "stop"}]})


async def healthy(request):
    return web.Response()


def run_mock(port, load):
    interval = load.interval_ms / 1000
    usage = {"prompt_tokens": 1, "completion_tokens": load.tokens, "total_tokens": 1 + load.tokens}

    async def complete(request):
        body = await request.json()
        if body.get("max_tokens") != load.tokens:
            return web.Response(status=400)
        streaming = body.get("stream") is True
        if streaming and body.get("stream_options", {}).get("include_usage") is not True:
            return web.Response(status=400)
        response = None
        if streaming:
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
        rng = random.Random(body["seed"])
        loop = asyncio.get_running_loop()
        deadline = loop.time()
        first = None
        remaining = load.tokens
        while remaining:
            size = min(remaining, rng.randint(1, 4))
            deadline += interval * rng.uniform(0.7, 1.3)
            await asyncio.sleep(max(0, deadline - loop.time()))
            last = perf_counter()
            if first is None:
                first = last
            if response is not None:
                await response.write(TOKEN_CHUNKS[size])
            remaining -= size
        timestamps = {"mock_first_s": first, "mock_last_s": last}
        if response is not None:
            await response.write(FINISH + sse(dict(timestamps, choices=[], usage=usage)) + DONE)
            return response
        return web.json_response(dict(timestamps, usage=usage, object="text_completion",
                                      choices=[{"index": 0, "text": "x" * load.tokens,
                                                "finish_reason": "stop"}]))

    app = web.Application()
    app.router.add_post(PATH, complete)
    app.router.add_get("/health", healthy)
    web.run_app(app, host="127.0.0.1", port=port, access_log=None,
                handler_cancellation=True, backlog=max(load.levels) * 2)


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


def process_usage(pid):
    """Return a snapshot reader for CPU seconds and RSS MiB."""
    try:
        import psutil
    except ImportError:
        if sys.platform != "linux":
            raise SystemExit("Install psutil in the benchmark environment to measure gateway resources.")
        ticks_per_second = os.sysconf("SC_CLK_TCK")
        page_mib = os.sysconf("SC_PAGE_SIZE") / (1024 ** 2)
        proc = Path(f"/proc/{pid}")

        def read():
            fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
            resident_pages = int((proc / "statm").read_text().split()[1])
            return (int(fields[11]) + int(fields[12])) / ticks_per_second, resident_pages * page_mib
    else:
        process = psutil.Process(pid)

        def read():
            times = process.cpu_times()
            return times.user + times.system, process.memory_info().rss / (1024 ** 2)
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


async def measure(base, load, level, streaming, seed, read_usage):
    ttfts, itls, e2es = [], [], []
    completed_tokens = 0
    body = {"model": MODEL, "prompt": "test", "max_tokens": load.tokens, "stream": streaming}
    if streaming:
        body["stream_options"] = {"include_usage": True}
    timeout = max(15, load.tokens * load.interval_ms * 0.0013 + 5)
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=level),
                                     timeout=aiohttp.ClientTimeout(total=timeout)) as client:
        start = perf_counter()
        measure_start = start + WARMUP
        measure_end = measure_start + WINDOW

        async def worker(index):
            nonlocal completed_tokens
            sequence = 0
            await asyncio.sleep(max(0, start + index * RAMP / level - perf_counter()))
            while (sent := perf_counter()) < measure_end:
                request = dict(body, seed=seed + index * 1_000_000 + sequence)
                sequence += 1
                received = 0
                first = last = None
                done = False
                async with client.post(base + PATH, json=request) as response:
                    response.raise_for_status()
                    if streaming:
                        async for line in response.content:
                            size = TOKEN_LINES.get(line, 0)
                            if size:
                                last = perf_counter()
                                if first is None:
                                    first = last
                                received += size
                            elif line.rstrip() == b"data: [DONE]":
                                done = True
                    else:
                        data = await response.json()
                        first, last = data["mock_first_s"], data["mock_last_s"]
                        received = data["usage"]["completion_tokens"]
                        done = len(data["choices"][0]["text"]) == received
                finished = perf_counter()
                if not done or received != load.tokens or first is None:
                    raise RuntimeError(f"Incomplete benchmark response ({received}/{load.tokens} tokens)")
                if measure_start <= finished < measure_end:
                    completed_tokens += received
                    ttfts.append((first - sent) * 1000)
                    itls.append((last - first) * 1000 / max(received - 1, 1))
                    e2es.append((finished - sent) * 1000)

        workers = [asyncio.create_task(worker(index)) for index in range(level)]
        try:
            await asyncio.sleep(max(0, measure_start - perf_counter()))
            wall_start = perf_counter()
            cpu_start, peak_rss = read_usage()
            cpu_end = cpu_start
            while (remaining := measure_end - perf_counter()) > 0:
                await asyncio.sleep(min(1, remaining))
                cpu_end, rss = read_usage()
                peak_rss = max(peak_rss, rss)
            cpu_pct = (cpu_end - cpu_start) / (perf_counter() - wall_start) * 100
            await asyncio.gather(*workers)
        finally:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
    return {
        "ttft_p95_ms": percentile(ttfts, 0.95), "itl_p50_ms": percentile(itls, 0.5),
        "itl_p95_ms": percentile(itls, 0.95), "e2e_p95_ms": percentile(e2es, 0.95),
        "tokens_per_s": completed_tokens / WINDOW, "gateway_cpu_pct": cpu_pct,
        "gateway_rss_mib": peak_rss, "completed_requests": len(ttfts),
    }


def metadata():
    try:
        import uvloop  # noqa: F401
    except ImportError:
        using_uvloop = False
    else:
        using_uvloop = True
    return {"os": platform.platform(), "python": platform.python_version(), "uvloop": using_uvloop,
            "cpu_count": os.cpu_count(),
            "git_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()}


async def benchmark(load):
    timeout = max(15, load.tokens * load.interval_ms * 0.0013 + 5)
    mock_port = free_port()
    mock = f"http://127.0.0.1:{mock_port}"
    rows = []
    with tempfile.TemporaryDirectory(prefix=".gateway-bench-", dir=ROOT) as directory:
        tmp = Path(directory)
        mock_log = tmp / "mock.log"
        mock_args = ["module", "bench.gateway_overhead", "--mock-port", str(mock_port),
                     "--levels", ",".join(map(str, load.levels)), "--tokens", str(load.tokens),
                     "--interval-ms", str(load.interval_ms)]
        with child(mock_args, mock_log) as upstream:
            await wait_ready(mock, upstream)
            port = free_port()
            config = tmp / "gateway.json"
            config.write_text(json.dumps({
                "auth": "off", "upstream_url": mock, "port": port, "timeout_s": timeout,
                "slos_path": (ROOT / "configs" / "slos.yaml").as_posix(),
                "log_path": (tmp / "requests.jsonl").as_posix(),
                "buckets": {"ttft": [0.05, 0.1, 1.5, 3.0, 5.0], "itl": [0.02, 0.05, 0.1], "e2e": [1.5, 3.0]},
            }), encoding="utf-8")
            gateway = f"http://127.0.0.1:{port}"
            gateway_log = tmp / "gateway.log"
            with child(["module", "gateway", "--config", str(config)], gateway_log) as proxy:
                await wait_ready(gateway, proxy)
                gateway_pid = interpreter_pid(gateway_log)
                details = metadata()
                details.update(load_pid=os.getpid(), mock_pid=interpreter_pid(mock_log), gateway_pid=gateway_pid)
                read_usage = process_usage(gateway_pid)
                paths = {"direct": mock, "gateway": gateway}
                for level_index, level in enumerate(load.levels):
                    for streaming, mode in ((True, "stream=true"), (False, "stream=false")):
                        print(f"Measuring {mode}, {level} streams", file=sys.stderr, flush=True)
                        trials = []
                        for repeat in range(load.repeats):
                            order = ("direct", "gateway") if (repeat + level_index) % 2 == 0 else ("gateway", "direct")
                            seed = load.seed + repeat * 1_000_000_000
                            trial = {"order": list(order), "seed": seed}
                            for arm in order:
                                trial[arm] = await measure(paths[arm], load, level, streaming, seed, read_usage)
                            trials.append(trial)
                        rows.append(result_row(level, mode, trials))
    workload = {"levels": load.levels, "tokens": load.tokens, "interval_ms": load.interval_ms,
                "repeats": load.repeats, "seed": load.seed, "warmup_s": WARMUP,
                "window_s": WINDOW, "chunk_tokens": [1, 4], "interval_jitter_pct": 30,
                "buffered_ttft_itl_source": "mock emission timestamps",
                "throughput_basis": "completion tokens in responses finished during window",
                "rss_basis": "peak gateway RSS per arm sampled every second"}
    save_results(load.out, details, workload, rows)
    print("Cells show median [min, max]; deltas are paired gateway minus direct.")
    print("Buffered TTFT/ITL use mock emission timestamps; E2E is client-observed.")
    print(f"Environment: {json.dumps(details)}")
    show_table(rows)
    print(f"\nResults JSON: {load.out}")


def parse_levels(text):
    try:
        levels = [int(item) for item in text.split(",")]
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected comma-separated positive stream counts") from exc
    if min(levels) <= 0 or len(set(levels)) != len(levels):
        raise argparse.ArgumentTypeError("stream counts must be positive and unique")
    return levels


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    levels = parser.add_mutually_exclusive_group()
    levels.add_argument("--levels", type=parse_levels, default=[64, 256, 512], help="stream counts to compare")
    levels.add_argument("--streams", type=int, help="single-level shorthand")
    parser.add_argument("--tokens", type=int, default=64, help="output tokens per request")
    parser.add_argument("--interval-ms", type=float, default=75, help="mean milliseconds between chunks")
    parser.add_argument("--repeats", type=int, default=3, help="paired repeats per level and mode")
    parser.add_argument("--seed", type=int, default=7, help="base seed for chunk sizes and timing jitter")
    parser.add_argument("--out", type=Path, default=Path("runs/gateway-overhead.json"), help="results JSON path")
    parser.add_argument("--mock-port", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.streams is not None:
        args.levels = [args.streams]
    if min(*args.levels, args.tokens, args.repeats) <= 0:
        parser.error("levels, tokens, and repeats must be positive")
    if not math.isfinite(args.interval_ms) or args.interval_ms <= 0:
        parser.error("--interval-ms must be finite and positive")
    if args.mock_port is not None:
        run_mock(args.mock_port, args)
    else:
        asyncio.run(benchmark(args))


if __name__ == "__main__":
    main()
