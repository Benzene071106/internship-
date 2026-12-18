"""Replay the same offered load under two policies against the CPU mock."""
import argparse
import asyncio
import random
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import median
import sys
from time import perf_counter
from uuid import uuid4

import aiohttp
from aiohttp import web
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gateway.app import create_app, load_config
from stress.mock_vllm import Knobs, app, serve
from twinpipe.contracts import TrafficRequest
from twinpipe.policy import PolicyGate, baseline_policy, load_policy


@dataclass(frozen=True)
class Arrival:
    req: TrafficRequest
    arrival_t: float


RETRY_DEADLINE_S = 900


def workload(flood=300, aiml_rate=60):
    specs = [(t, w, r) for t, w, r in [("AIML", "ai-tutor", aiml_rate), ("CSE", "batch-eval", flood)] if r]
    return sorted((Arrival(TrafficRequest(req_id=f"{tenant}-{i}", ts=i / rate, tenant=tenant,
                                         workload=batch, prompt_tokens=8, max_tokens=4), i / rate)
                   for tenant, batch, rate in specs for i in range(rate * 2)), key=lambda a: a.arrival_t)


@asynccontextmanager
async def backend_for(upstream):
    if upstream:
        yield upstream
        return
    capacity = asyncio.Semaphore(32)

    @web.middleware
    async def limit_backend(request, handler):
        async with capacity:
            return await handler(request)

    mock = app(Knobs(latency=0.12))
    mock.middlewares.append(limit_backend)
    async with serve(mock) as backend:
        yield backend


async def trial(policy, log, upstream=None, model=None, flood=300, max_tokens=4, prompt_words=1, distinct=False,
                retry=False, work_conserving=False, aiml_rate=60):
    arrivals = workload(flood, aiml_rate)
    gate = PolicyGate(policy, "12:00")
    limits = {item.req.tenant: cap for item in arrivals
              if (cap := gate.cap(gate.rule_index(item.req, item.arrival_t))) is not None}
    async with backend_for(upstream) as backend:
        config = replace(load_config(ROOT / "configs/gateway.yaml"), upstream_url=backend,
                         log_path=log, group_limits=limits,
                         cap_yield={"CSE": (("AIML",), 30.0)} if work_conserving and "CSE" in limits else {})
        async with serve(create_app(config)) as gateway, aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit=0)) as client:
            start = perf_counter()

            async def send(item):
                await asyncio.sleep(max(0, start + item.arrival_t - perf_counter()))
                words = " ".join(["fixture"] * prompt_words)
                attempts = 0
                while True:
                    attempts += 1
                    async with client.post(gateway + "/v1/completions", headers={"X-Group": item.req.tenant},
                                           json={"prompt": f"request {uuid4().hex} {words}" if distinct else words, "max_tokens": max_tokens,
                                                 **({"ignore_eos": True} if max_tokens != 4 else {}), **({"model": model} if model else {})}) as response:
                        await response.read()
                    elapsed = perf_counter() - start
                    # CSE honours the 429 with capped exponential backoff and jitter; the cap sends no Retry-After.
                    if not (retry and item.req.tenant == "CSE" and response.status == 429 and elapsed < RETRY_DEADLINE_S):
                        return item.req.tenant, response.status, elapsed - item.arrival_t, attempts, elapsed
                    await asyncio.sleep(min(4.0, 0.25 * 2 ** min(attempts - 1, 4)) * random.uniform(0.5, 1.0))

            completed = await asyncio.gather(*(send(item) for item in arrivals))
    offered = Counter(item.req.tenant for item in arrivals)
    served = Counter(tenant for tenant, status, *_ in completed if status == 200)
    protected = [t for tenant, status, t, *_ in completed if tenant == "AIML" and status == 200]
    flood_429 = sum(tenant == "CSE" and status == 429 for tenant, status, *_ in completed)
    aiml = served["AIML"] / offered["AIML"] if offered["AIML"] else float("nan")
    row = [*(np.percentile(protected, [50, 95, 99]) * 1000 if protected else [float("nan")] * 3), aiml,
           flood_429, aiml, served["CSE"] / offered["CSE"]]
    if retry:
        cse = [(t, n, end) for tenant, status, t, n, end in completed if tenant == "CSE" and status == 200]
        row += [sum(n - 1 for _, n, _ in cse), max(end for *_, end in cse) if cse else float("nan"),
                np.percentile([t for t, *_ in cse], 95) if cse else float("nan")]
    return row, limits


async def run(out, upstream=None, model=None, label="mock backend, CPU", flood=300, max_tokens=4, prompt_words=1,
              distinct=False, retry=False, work_conserving=False):
    path = ROOT / "configs/policies/burst_cap.yaml"
    policies = [baseline_policy(), load_policy(path)]
    out.mkdir(parents=True, exist_ok=True)
    backend_text = (f"The backend is a real vLLM server ({label}) at {upstream}. " if upstream
                    else "The mock has 120 ms latency and 32 backend slots. ")
    lines = [f"# Fairness results ({label})", "",
             f"Offered load 60 req/s per tenant before the flood. CSE offers {flood} req/s for both seconds. "
             f"{backend_text}Requests traverse the real gateway. "
             "The policy clock starts at 12:00. The gateway enforces the configured group cap and has no "
             "priority scheduler. Demand-normalised share is successful completions through drain divided "
             f"by offered requests (120 AIML, {2 * flood} CSE per repeat). Latency is for successful AIML requests."
             + ("" if (max_tokens, prompt_words) == (4, 1) else f" Every request asks for {max_tokens} output tokens (EOS ignored) "
                f"with a prompt of {prompt_words} repeated words (about {prompt_words}-{2 * prompt_words} tokens).")
             + (" Each prompt starts with a unique random request id, so prompts share no cached prefix." if distinct else "")
             + (f" CSE retries every HTTP 429 with capped exponential backoff (0.25-4 s, jitter) for up to {RETRY_DEADLINE_S} s; "
                "CSE job s is when the last CSE request succeeded, from trial start; CSE p95 s includes retry waits." if retry else ""),
             "", "| Policy | Repeat | AIML p50 ms | AIML p95 ms | AIML p99 ms | AIML success rate | CSE HTTP 429 | AIML served/offered | CSE served/offered |"
             + (" CSE retries | CSE job s | CSE p95 s |" if retry else ""),
             "|---|---|---:|---:|---:|---:|---:|---:|---:|" + ("---:|---:|---:|" if retry else "")]
    applied = {}
    log = out / "gateway.jsonl"
    if log.exists():
        raise ValueError("Choose a fresh fairness output directory")
    for policy in policies:
        trials = [await trial(policy, log, upstream, model, flood, max_tokens, prompt_words, distinct, retry,
                              work_conserving)
                  for _ in range(3)]
        rows = [row for row, _ in trials]
        applied[policy.name] = trials[0][1]
        for i, row in enumerate(rows, 1):
            lines.append(f"| {policy.name} | {i} | " + " | ".join(f"{v:.3f}" for v in row) + " |")
        values = [f"{median(col):.3f} [{min(col):.3f}, {max(col):.3f}]" for col in zip(*rows)]
        lines.append(f"| {policy.name} | median [min, max] | " + " | ".join(values) + " |")
    lines.extend(["", "Applied gateway group_limits: " + str(applied), "", "## Configurations", "", "No policy", "", "```yaml", "name: baseline", "rules: []",
                  "```", "", "Burst cap", "", "```yaml", path.read_text(encoding="utf-8").rstrip(), "```", ""])
    (out / "results.md").write_text("\n".join(lines), encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "out/fairness")
    parser.add_argument("--upstream", help="base URL of a real vLLM server; default is the CPU mock")
    parser.add_argument("--model", help="model name sent to the real server")
    parser.add_argument("--label", default="real vLLM", help="report label when --upstream is used")
    parser.add_argument("--flood", type=int, default=300, help="CSE offered req/s (default 300)")
    parser.add_argument("--max-tokens", type=int, default=4, help="output tokens per request (default 4)")
    parser.add_argument("--prompt-words", type=int, default=1, help="repeated words in each prompt (default 1)")
    parser.add_argument("--distinct-prompts", action="store_true",
                        help="start each prompt with a unique request number to defeat prefix caching")
    parser.add_argument("--cse-retry", action="store_true",
                        help="CSE retries HTTP 429 with backoff; reports retries and CSE job completion time")
    parser.add_argument("--work-conserving", action="store_true",
                        help="apply the CSE cap only while AIML traffic was seen in the last 30 s")
    args = parser.parse_args(argv)
    if min(args.flood, args.max_tokens, args.prompt_words) < 1:
        parser.error("--flood, --max-tokens and --prompt-words must be positive")
    if args.upstream and not args.model:
        parser.error("--upstream needs --model")
    asyncio.run(run(args.out, args.upstream, args.model, args.label if args.upstream else "mock backend, CPU", args.flood,
                    args.max_tokens, args.prompt_words, args.distinct_prompts, args.cse_retry,
                    args.work_conserving))


if __name__ == "__main__":
    main()
