"""Replay the same offered load under two policies against the CPU mock."""
import argparse
import asyncio
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

import aiohttp
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from stress.mock_vllm import Knobs, app, serve
from twinpipe.contracts import TrafficRequest
from twinpipe.policy import PolicyGate, baseline_policy, load_policy


@dataclass(frozen=True)
class Arrival:
    req: TrafficRequest
    arrival_t: float


def workload():
    specs = [("AIML", "ai-tutor", 60), ("CSE", "batch-eval", 300)]
    return sorted((Arrival(TrafficRequest(req_id=f"{tenant}-{i}", ts=i / rate, tenant=tenant,
                                         workload=batch, prompt_tokens=8, max_tokens=4), i / rate)
                   for tenant, batch, rate in specs for i in range(rate * 2)), key=lambda a: a.arrival_t)


async def trial(policy):
    arrivals = iter(workload())
    pending = next(arrivals, None)
    waiting, active, completed = [], {}, []
    counts = Counter()
    gate = PolicyGate(policy, "12:00")
    async with serve(app(Knobs(latency=0.12))) as backend, aiohttp.ClientSession() as client:
        start = perf_counter()

        async def send(item):
            async with client.post(backend + "/v1/completions", json={"prompt": "fixture", "max_tokens": 4}) as response:
                response.raise_for_status()
                await response.read()
            return perf_counter() - start

        while pending or waiting or active:
            now = perf_counter() - start
            while pending and pending.arrival_t <= now:
                waiting.append(pending)
                pending = next(arrivals, None)
            for task in tuple(active):
                if task.done():
                    item, index = active.pop(task)
                    counts[index] -= 1
                    completed.append((item, task.result()))
            for item, index in gate.select(waiting, now, counts, len(active))[:32 - len(active)]:
                waiting.remove(item)
                counts[index] += 1
                active[asyncio.create_task(send(item))] = item, index
            if pending or waiting or active:
                await asyncio.sleep(0.001)
    span = max(finish for _, finish in completed)
    hits = Counter(item.req.tenant for item, _ in completed)
    protected = [finish - item.arrival_t for item, finish in completed if item.req.tenant == "AIML"]
    fairness = sum(hits.values()) ** 2 / (2 * sum(n * n for n in hits.values()))
    # Also record the Jain index over the common two-second offered-load window.
    timely = Counter(item.req.tenant for item, finish in completed if finish <= 2)
    jain = sum(timely.values()) ** 2 / (2 * sum(n * n for n in timely.values()))
    return [*np.percentile(protected, [50, 95]) * 1000, timely["AIML"] / 2, jain, hits["AIML"] / span, fairness]


async def run(out):
    path = ROOT / "configs/policies/burst_cap.yaml"
    policies = [baseline_policy(), load_policy(path)]
    out.mkdir(parents=True, exist_ok=True)
    lines = ["# Fairness results (mock backend, CPU)", "",
             "Offered load 60 req/s per tenant before the flood. CSE offers 300 req/s for both seconds. "
             "The mock has 120 ms latency and the harness serves at most 32 concurrent requests. "
             "Latency includes admission waiting. The policy clock starts at 12:00. Jain indices use completed request rates.",
             "", "| Policy | Repeat | AIML p50 ms | AIML p95 ms | AIML req/s (2 s) | Jain (2 s) | AIML req/s (through drain) | Jain (through drain) |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for policy in policies:
        rows = [await trial(policy) for _ in range(3)]
        for i, row in enumerate(rows, 1):
            lines.append(f"| {policy.name} | {i} | " + " | ".join(f"{v:.3f}" for v in row) + " |")
        values = [f"{median(col):.3f} [{min(col):.3f}, {max(col):.3f}]" for col in zip(*rows)]
        lines.append(f"| {policy.name} | median [min, max] | " + " | ".join(values) + " |")
    lines.extend(["", "## Configurations", "", "No policy", "", "```yaml", "name: baseline", "rules: []",
                  "```", "", "Burst cap", "", "```yaml", path.read_text(encoding="utf-8").rstrip(), "```", ""])
    (out / "results.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "out/fairness")
    asyncio.run(run(parser.parse_args().out))
