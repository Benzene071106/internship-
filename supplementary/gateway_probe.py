"""Supplementary paired TTFT probes against vLLM or a fixed-delay CPU SSE stub."""
import argparse
import asyncio
import csv
import json
import os
from pathlib import Path
import random
import socket
import sys
import time

import aiohttp
from aiohttp import web
import numpy as np
import psutil
import yaml

from b200.loadtest import GAUGE, fetch_metrics, read_completion_stream, scalar


async def fixed_completion(request):
    await request.json()
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    await response.prepare(request)
    for delay, token in ((0.002, "first"), (0.001, "second")):
        await asyncio.sleep(delay)
        event = json.dumps({"choices": [{"index": 0, "text": token}]})
        await response.write(f"data: {event}\n\n".encode())
    await response.write(b'data: {"choices":[],"usage":{"completion_tokens":2}}\n\ndata: [DONE]\n\n')
    await response.write_eof()
    return response


async def stub_health(_request):
    return web.Response(status=200)


async def start_stub():
    app = web.Application()
    app.router.add_get("/health", stub_health)
    app.router.add_post("/v1/completions", fixed_completion)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    return runner, f"http://127.0.0.1:{runner.addresses[0][1]}"


async def request_ttft(session, base, model, prompt, max_tokens):
    payload = dict(model=model, prompt=prompt, stream=True, temperature=0,
                   max_tokens=max_tokens, min_tokens=max_tokens, ignore_eos=True,
                   stream_options={"include_usage": True})
    start = time.perf_counter()
    async with session.post(base + "/v1/completions", json=payload) as response:
        response.raise_for_status()
        tokens, ttft, _, chunks = await read_completion_stream(response.content, start)
    if tokens != max_tokens or not chunks:
        raise ValueError(f"Expected {max_tokens} generated tokens, saw {tokens} in {chunks} chunks")
    return ttft * 1000


async def sample_queue(session, base, output):
    with output.open("x", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("unix_s", "running", "waiting"))
        while True:
            snapshot = await fetch_metrics(session, base)
            if snapshot and all(any(name in snapshot for name in GAUGE[key]) for key in ("running", "waiting")):
                writer.writerow((time.time(), scalar(snapshot, GAUGE["running"]), scalar(snapshot, GAUGE["waiting"])))
            else:
                writer.writerow((time.time(), "", ""))
            stream.flush()
            await asyncio.sleep(1)


async def wait_gateway(session, endpoint, process):
    for _ in range(100):
        if process.returncode is not None:
            break
        try:
            async with session.get(endpoint + "/health", timeout=1) as response:
                if response.status == 200:
                    return
        except (aiohttp.ClientError, asyncio.TimeoutError):
            pass
        await asyncio.sleep(0.1)
    raise RuntimeError("Gateway did not start; see gateway.log")


def cpu_seconds(process):
    processes = [process, *process.children(recursive=True)]
    return sum(p.cpu_times().user + p.cpu_times().system for p in processes)


def summaries(measurements, seed, live):
    samples = np.array([(d, g) for _, d, g in measurements])
    delta = samples[:, 1] - samples[:, 0]
    result = {"requests_measured": len(samples) * 2, "pairs_measured": len(samples),
              "direct_ttft_ms": dict(zip(("p50", "p95"), np.percentile(samples[:, 0], (50, 95)))),
              "gateway_ttft_ms": dict(zip(("p50", "p95"), np.percentile(samples[:, 1], (50, 95)))),
              "paired_added_ttft_ms": dict(zip(("p50", "p95"), np.percentile(delta, (50, 95)))),
              "quantile_difference_ms": dict(zip(("p50", "p95"), np.diff(np.percentile(samples, (50, 95), axis=0), axis=1).flat))}
    if live:
        strata = [np.array([g - d for order, d, g in measurements if order == o]) for o in ("AB", "BA")]
        rng = np.random.default_rng(seed)
        draws = [np.median(np.concatenate([rng.choice(s, size=len(s)) for s in strata])) for _ in range(10000)]
        lo, hi = np.percentile(draws, (2.5, 97.5))
        result.update(paired_median_bootstrap_95_ms=[lo, hi],
                      interval_resolves_3ms_width=bool(hi - lo <= 6.0),
                      by_order={o: {"pairs": len(s), "paired_median_ms": np.median(s)}
                                for o, s in zip(("AB", "BA"), strata)})
    return result


async def collect(session, upstream, endpoint, model, args, gateway_process):
    live = args.mode == "live"
    tokens = 16 if live else 2
    rng = random.Random(args.seed)
    routes = {"A": upstream, "B": endpoint}
    last_start = 0.0

    async def timed(arm, prompt):
        nonlocal last_start
        if live:
            await asyncio.sleep(max(0.0, last_start + 0.5 - time.perf_counter()))
        last_start = time.perf_counter()
        return await request_ttft(session, routes[arm], model, prompt, tokens)

    retained = []
    with (args.out / "pairs.csv").open("x", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("order", "pair", "discarded", "direct_ttft_ms", "gateway_ttft_ms"))
        cpu_start = cpu_seconds(gateway_process)
        start = time.perf_counter()
        physical_requests = 0
        orders = ("AB", "BA") if live else ("AB",)
        for order in orders:
            if order == "BA":
                # The bridge keeps the on-wire sequence A,B,A,B at the order boundary.
                await timed("A", [1000] * 256)
                physical_requests += 1
            for pair in range(args.pairs + args.discard):
                prompt = [rng.randrange(1000, 30001) for _ in range(256)]
                values = {arm: await timed(arm, prompt) for arm in order}
                physical_requests += 2
                discarded = pair < args.discard
                writer.writerow((order, pair + 1, discarded, values["A"], values["B"]))
                stream.flush()
                if not discarded:
                    retained.append((order, values["A"], values["B"]))
                if (pair + 1) % 100 == 0:
                    print(f"{order} pairs completed: {pair + 1}", flush=True)
        elapsed = time.perf_counter() - start
        cpu = cpu_seconds(gateway_process) - cpu_start
    result = summaries(retained, args.seed, live)
    result.update(label="shared-GPU gateway diagnostic" if live else "gateway-only overhead, no model",
                  seed=args.seed, physical_requests=physical_requests, discarded_pairs_per_order=args.discard,
                  average_offered_req_s=physical_requests / elapsed,
                  gateway_cpu_seconds=cpu, gateway_cpu_percent_one_core=100 * cpu / elapsed)
    return result


async def run(args):
    args.out.mkdir(parents=True)
    stub = gateway = queue_sampler = None
    root = Path(__file__).resolve().parents[1]
    try:
        upstream = args.upstream
        model = "Qwen/Qwen3-32B-FP8"
        if args.mode == "stub":
            stub, upstream = await start_stub()
            model = "fixed-sse"
        with socket.socket() as port_check:
            port_check.bind(("127.0.0.1", args.gateway_port))
        endpoint = f"http://127.0.0.1:{args.gateway_port}"
        config = yaml.safe_load((root / "configs/gateway.yaml").read_text())
        config.update(upstream_url=upstream, port=args.gateway_port,
                      slos_path=str(root / "configs/slos.yaml"), log_path=str(args.out / "gateway.jsonl"))
        config_file = args.out / "gateway-config.json"
        config_file.write_text(json.dumps(config, indent=2) + "\n")
        env = {k: v for k, v in os.environ.items() if k not in (
            "FORCE", "OPS_API_KEY", "VLLM_API_KEY", "OPS_GATEWAY_TEST_DELAY_MS")}
        with (args.out / "gateway.log").open("x") as log:
            gateway = await asyncio.create_subprocess_exec(sys.executable, "-B", "-m", "gateway",
                "--config", str(config_file), cwd=root, env=env, stdout=log, stderr=log)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
            await wait_gateway(session, endpoint, gateway)
            if args.mode == "live":
                async with session.get(upstream + "/health") as response:
                    response.raise_for_status()
                queue_sampler = asyncio.create_task(sample_queue(session, upstream, args.out / "queue.csv"))
            result = await collect(session, upstream, endpoint, model, args, psutil.Process(gateway.pid))
            if queue_sampler:
                queue_sampler.cancel()
                await asyncio.gather(queue_sampler, return_exceptions=True)
                queue_sampler = None
                rows = list(csv.DictReader((args.out / "queue.csv").open()))
                observed = [float(row["waiting"]) for row in rows if row["waiting"]]
                result.update(queue_samples=len(observed), queue_missing_samples=len(rows) - len(observed),
                              queue_waiting_max=max(observed, default=None))
        summary = json.dumps(result, indent=2) + "\n"
        (args.out / "summary.json").write_text(summary)
        print(summary, end="")
    finally:
        if queue_sampler:
            queue_sampler.cancel()
            await asyncio.gather(queue_sampler, return_exceptions=True)
        if gateway and gateway.returncode is None:
            gateway.terminate()
            try:
                await asyncio.wait_for(gateway.wait(), 5)
            except asyncio.TimeoutError:
                gateway.kill()
                await gateway.wait()
        if stub:
            await stub.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("live", "stub"))
    parser.add_argument("--out", required=True, type=lambda p: Path(p).resolve())
    parser.add_argument("--upstream", default="http://127.0.0.1:18000")
    parser.add_argument("--gateway-port", type=int, default=18011)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--pairs", type=int, help="retained pairs per order")
    parser.add_argument("--discard", type=int, help="warmup pairs discarded per order")
    args = parser.parse_args()
    if args.pairs is None:
        args.pairs = 1000 if args.mode == "live" else 2500
    if args.discard is None:
        args.discard = 50 if args.mode == "live" else 0
    if args.pairs < 1 or args.discard < 0:
        parser.error("requires at least one retained pair and nonnegative warmup")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
