"""Measure what the Gateway adds to the first token at p99, with authentication and token limits on.

Requests arrive at random times and each goes to one of three targets by chance, so all three see the same machine load:
the mock itself, a Gateway with auth off, and a Gateway with keys, budgets, cache salts and usage in every piece.
The mock's first-token delay is known from the seed. It is subtracted, so only the added time is left.

    python bench/gateway_p99.py --rate 45 --seconds 110
"""
import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import platform
import random
import sys
import tempfile
from time import perf_counter

import aiohttp

if __package__:
    from .gateway_overhead import MODEL, PATH, ROOT, TOKEN_LINES, child, free_port, wait_ready
    from .gateway_results import percentile
else:
    from gateway_overhead import MODEL, PATH, ROOT, TOKEN_LINES, child, free_port, wait_ready
    from gateway_results import percentile

TOKENS, INTERVAL_MS, WARMUP = 64, 75, 5


def scheduled(seed):
    """Milliseconds until the mock sends its first piece."""
    rng = random.Random(seed)
    rng.randint(1, 4)
    return INTERVAL_MS * rng.uniform(0.7, 1.3)


def gateway_config(folder, name, port, upstream, **extra):
    path = folder / f"{name}.json"
    path.write_text(json.dumps({
        "upstream_url": upstream, "port": port, "timeout_s": 30, "slos_path": (ROOT / "configs" / "slos.yaml").as_posix(),
        "log_path": (folder / f"{name}.jsonl").as_posix(),
        "buckets": {"ttft": [0.05, 0.1, 1.5, 3.0, 5.0], "itl": [0.02, 0.05, 0.1], "e2e": [1.5, 3.0]}, **extra}), encoding="utf-8")
    return ["module", "gateway", "--config", str(path)]


async def drive(targets, rate, seconds, rng):
    added = {name: [] for name in targets}

    async def one(client, name, seed, count):
        url, headers = targets[name]
        body = {"model": MODEL, "prompt": "test", "max_tokens": TOKENS, "stream": True, "seed": seed,
                "stream_options": {"include_usage": True}}
        sent, first = perf_counter(), None
        async with client.post(url + PATH, json=body, headers=headers) as reply:
            reply.raise_for_status()
            async for line in reply.content:
                if first is None and line in TOKEN_LINES:
                    first = perf_counter()
        if count:
            added[name].append((first - sent) * 1000 - scheduled(seed))
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as client, asyncio.TaskGroup() as group:
        start = due = perf_counter()
        while due < start + WARMUP + seconds:
            await asyncio.sleep(max(0, due - perf_counter()))
            group.create_task(one(client, rng.choice(list(targets)), rng.getrandbits(40), due > start + WARMUP))
            due += rng.expovariate(rate)
    return added


def interval(values, base, quantile, rng):
    """95% bootstrap interval of the difference between two quantiles."""
    found = sorted(percentile(rng.choices(values, k=len(values)), quantile) - percentile(rng.choices(base, k=len(base)), quantile)
                   for _ in range(1000))
    return found[25], found[974]


async def main(args):
    rng, key = random.Random(args.seed), "local-benchmark-key"
    with tempfile.TemporaryDirectory(prefix=".gateway-bench-", dir=ROOT) as folder:
        folder = Path(folder)
        ports = [free_port() for _ in range(3)]
        mock, open_mode, secured = (f"http://127.0.0.1:{port}" for port in ports)
        (folder / "policy.yaml").write_text("daily_token_budget: {bench: 1000000000}\ntokens_per_minute: {bench: 1000000000}\n")
        tenants = [{"name": "bench", "keys": [{"id": "k", "sha256": sha256(key.encode()).hexdigest()}]}]
        with child(["module", "bench.gateway_overhead", "--mock-port", str(ports[0]), "--levels", "512", "--tokens", str(TOKENS),
                    "--interval-ms", str(INTERVAL_MS)], folder / "mock.log") as a, \
                child(gateway_config(folder, "open", ports[1], mock, auth="off"), folder / "open.log") as b, \
                child(gateway_config(folder, "secured", ports[2], mock, tenants=tenants, group_limits={"bench": 10_000},
                                     policy_path=str(folder / "policy.yaml")), folder / "secured.log") as c:
            for url, process in ((mock, a), (open_mode, b), (secured, c)):
                await wait_ready(url, process)
            added = await drive({"direct": (mock, {}), "auth off": (open_mode, {}),
                                 "auth and limits on": (secured, {"Authorization": f"Bearer {key}"})}, args.rate, args.seconds, rng)
    print(f"Python {platform.python_version()}, {args.rate} requests per second in total, {args.seconds} s")
    for name, values in added.items():
        line = f"{name}: n={len(values)}"
        for quantile in (0.5, 0.95, 0.99):
            line += f", p{quantile * 100:g} {percentile(values, quantile):.2f} ms"
            if name != "direct":
                low, high = interval(values, added["direct"], quantile, rng)
                line += f" (added {percentile(values, quantile) - percentile(added['direct'], quantile):.2f}, 95% {low:.2f} to {high:.2f})"
        print(line)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rate", type=float, default=45)
    parser.add_argument("--seconds", type=float, default=110)
    parser.add_argument("--seed", type=int, default=7)
    sys.exit(asyncio.run(main(parser.parse_args())))
