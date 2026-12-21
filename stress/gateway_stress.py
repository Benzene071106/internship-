"""Exercise the gateway subprocess against the loopback mock."""
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import json
from math import ceil
import os
from pathlib import Path
import random
import re
import socket
from statistics import median
import subprocess
import sys
from time import monotonic

import aiohttp
import yaml

from stress.mock_vllm import Knobs, app, loopback, serve


ROOT = Path(__file__).resolve().parents[1]
FAULTS = ("429", "500", "503", "disconnect", "slow_first", "hang", "malformed")
RSS_MIB_LIMIT = 32
FD_LIMIT = 4
TASK_LIMIT = 2


def free_port():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


@asynccontextmanager
async def gateway(out, upstream, port=None, instrument=False):
    out.mkdir(parents=True)
    port = port or free_port()
    config = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))
    config.update(upstream_url=loopback(upstream), port=port, timeout_s=1,
                  slos_path=str(ROOT / "configs/slos.yaml"), log_path=str(out / "requests.jsonl"))
    target = out / "gateway.json"
    target.write_text(json.dumps(config), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("OPS_API_KEY", "OPS_API_KEY_FILE", "OPS_GATEWAY_TEST_DELAY_MS")}
    env["STRESS_TASK_SAMPLES"] = str(out / "tasks.txt")
    module = "stress.gateway_child" if instrument else "gateway"
    with (out / "gateway.log").open("wb") as log:
        proc = subprocess.Popen([sys.executable, "-m", module, "--config", str(target)], cwd=ROOT,
                                env=env, stdout=log, stderr=subprocess.STDOUT)
        base = f"http://127.0.0.1:{port}"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=0.3)) as client:
                deadline = monotonic() + 10
                while monotonic() < deadline and proc.poll() is None:
                    try:
                        async with client.get(base + "/health", allow_redirects=False) as response:
                            if response.status == 200:
                                break
                    except (aiohttp.ClientError, TimeoutError):
                        pass
                    await asyncio.sleep(0.05)
                else:
                    raise RuntimeError(f"Gateway failed to start; see {out / 'gateway.log'}")
            yield base, proc.pid
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    await asyncio.to_thread(proc.wait, 5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    await asyncio.to_thread(proc.wait)


async def request(session, base, index, fault="", *, simultaneous=False):
    base = loopback(base)
    route = "/v1/completions" if index % 2 == 0 else "/v1/chat/completions"
    body = {"model": "fixture", "prompt": "fixture", "messages": [{"role": "user", "content": "fixture"}],
            "stream": simultaneous or index % 3 != 0, "max_tokens": 8, "stress_id": index, "stress_fault": fault}
    kwargs = {"json": body}
    if fault == "bad-json":
        kwargs = {"data": b"{", "headers": {"Content-Type": "application/json"}}
    elif fault == "oversize":
        kwargs = {"json": {"prompt": "x" * (2 * 1024 * 1024), "stream": True}}
    elif fault == "unknown-route":
        route = "/missing"
    elif fault == "cancel":
        body["stream"] = True
    started = monotonic()
    code = None
    first = None
    sse = b""
    try:
        async with session.post(base + route, **kwargs, allow_redirects=False) as response:
            code = response.status
            if code != 200 or not body["stream"]:
                await response.read()
                outcome = str(code)
            else:
                async for chunk in response.content.iter_any():
                    if first is None:
                        first = monotonic() - started
                    if fault == "cancel":
                        response.close()
                        return "cancelled", monotonic() - started, first
                    sse += chunk
                outcome = "complete" if b"data: [DONE]" in sse else "incomplete"
    except (aiohttp.ClientError, TimeoutError) as exc:
        outcome = type(exc).__name__
    return outcome, monotonic() - started, first


def stats(values):
    values = sorted(values)
    return {f"p{p}": values[ceil(len(values) * p / 100) - 1] * 1000 if values else None for p in (50, 95, 99)}


def summary(samples):
    return {"requests": len(samples), "outcomes": dict(Counter(x[0] for x in samples)),
            "e2e_ms": stats([x[1] for x in samples]), "first_byte_ms": stats([x[2] for x in samples if x[2] is not None])}


async def send_rate(base, duration, low, high, limit):
    samples, active = [], set()
    shed = peak = index = 0
    begun = next_at = monotonic()
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=limit),
                                     timeout=aiohttp.ClientTimeout(total=4)) as session:
        async def track(i):
            samples.append(await request(session, base, i))
        while next_at < begun + duration:
            await asyncio.sleep(max(0, next_at - monotonic()))
            if len(active) < limit:
                task = asyncio.create_task(track(index))
                active.add(task)
                task.add_done_callback(active.discard)
                peak = max(peak, len(active))
            else:
                shed += 1
            rate = low + (high - low) * (next_at - begun) / duration
            index += 1
            next_at += 1 / rate
        await asyncio.gather(*active)
    return {**summary(samples), "scheduled": index, "shed": shed, "peak_inflight": peak}


def resources(pid):
    proc = Path(f"/proc/{pid}")
    if not proc.is_dir():
        return None
    fields = (proc / "status").read_text().splitlines()
    rss = int(next(row for row in fields if row.startswith("VmRSS:")).split()[1]) / 1024
    return {"rss_mib": rss, "fds": len(list((proc / "fd").iterdir()))}


async def idle(base):
    async with aiohttp.ClientSession() as client:
        for _ in range(25):
            async with client.get(loopback(base) + "/metrics", allow_redirects=False) as response:
                text = await response.text()
            lines = re.findall(r"(?m)^gateway_inflight\{[^}]*\} ([0-9.e+-]+)$", text)
            if lines and all(float(x) == 0 for x in lines):
                return True
            await asyncio.sleep(0.1)
    return False


def logs(out):
    path = out / "requests.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


async def run_gateway(out, full):
    port = free_port()
    async with serve(app(Knobs(token_rate=40))) as upstream:
        ramp_dir = out / "ramp"
        async with gateway(ramp_dir, upstream, port) as (base, pid):
            before = resources(pid)
            direct = await send_rate(upstream, 3 if full else 1, 20, 20, 20)
            proxied = await send_rate(base, 3 if full else 1, 20, 20, 20)
            overhead = {metric: {key: proxied[metric][key] - direct[metric][key]
                                                if None not in (proxied[metric][key], direct[metric][key]) else None
                                            for key in direct[metric]} for metric in ("e2e_ms", "first_byte_ms")}
            ramp = await send_rate(base, 600 if full else 3, 1, 500 if full else 40, 2000 if full else 64)
            cohort = 2000 if full else 32
            async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=cohort),
                                             timeout=aiohttp.ClientTimeout(total=4)) as client:
                burst = summary(await asyncio.gather(*(request(client, base, i, simultaneous=True) for i in range(cohort))))
                scenarios = (*FAULTS, "cancel", "oversize", "bad-json", "unknown-route")
                faults = {case: (await request(client, base, i, case))[0] for i, case in enumerate(scenarios)}
                rng = random.Random(7)
                mixed = summary(await asyncio.gather(*(request(client, base, i, rng.choice(FAULTS))
                                                       for i in range(70 if full else 14))))
            settled = await idle(base)
            after = resources(pid)
            expected_logs = proxied["requests"] + ramp["requests"] + burst["requests"] + len(scenarios) - 1 + mixed["requests"]
            seen_logs = len(logs(ramp_dir))

        for i in range(50 if full else 4):
            async with gateway(out / f"restart-{i:02}", upstream, port) as (base, _):
                async with aiohttp.ClientSession() as client:
                    outcome, *_ = await request(client, base, i)
                    if outcome not in {"200", "complete"}:
                        raise RuntimeError(f"Gateway restart {i} could not serve a request")

        soak_dir = out / "soak"
        async with gateway(soak_dir, upstream, port, instrument=True) as (base, pid):
            await send_rate(base, 5 if full else 1, 50, 50, 100)
            baseline = resources(pid)
            before_tasks = read_tasks(soak_dir)
            samples = []
            async def sample():
                while True:
                    if (sampled := resources(pid)) is not None:
                        samples.append(sampled)
                    await asyncio.sleep(1)
            reporter = asyncio.create_task(sample())
            try:
                steady = await send_rate(base, 1800 if full else 3, 50, 50, 100)
            finally:
                reporter.cancel()
                await asyncio.gather(reporter, return_exceptions=True)
            soak_idle = await idle(base)
            await asyncio.sleep(0.5)
            after_tasks = read_tasks(soak_dir)
            final = resources(pid)
            tail = samples[-min(len(samples), 30):]
            checks = {
                "rss": None if baseline is None or not tail else median(x["rss_mib"] for x in tail)
                    - baseline["rss_mib"] <= RSS_MIB_LIMIT,
                "fds": None if baseline is None or final is None else final["fds"] - baseline["fds"] <= FD_LIMIT,
                "tasks": None if not before_tasks or not after_tasks else min(after_tasks[-2:])
                    - min(before_tasks[-2:]) <= TASK_LIMIT,
                "idle": soak_idle,
            }
    return {"added_latency_ms": overhead, "direct": direct, "proxied": proxied, "ramp": ramp, "burst": burst,
            "faults": faults, "mixed": mixed, "inflight_zero": settled, "expected_log_lines": expected_logs,
            "actual_log_lines": seen_logs, "log_lines_match": seen_logs == expected_logs,
            "before": before, "after": after, "restarts": 50 if full else 4,
            "steady": steady, "steady_resources": {"baseline": baseline, "final": final, "samples": samples,
                                                    "before_tasks": before_tasks, "after_tasks": after_tasks},
            "steady_checks": checks}


def read_tasks(out):
    path = out / "tasks.txt"
    return [int(line) for line in path.read_text(encoding="utf-8").splitlines() if line.isdecimal()] if path.exists() else []
