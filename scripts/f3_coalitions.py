"""Measure every tenant coalition through the gateway with streamed TTFT, for the F3 interference check."""
import argparse
import asyncio
from dataclasses import replace
from itertools import combinations
import json
from pathlib import Path
import sys
from time import perf_counter
from uuid import uuid4

import aiohttp
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gateway.app import create_app, load_config
from scripts.fairness import backend_for
from stress.mock_vllm import serve

RATES = {"AIML": 60, "CSE": None, "OPS": 10}  # req/s for 2 s; CSE uses the flood rate


def arrivals(coalition, flood):
    rates = {t: (flood if t == "CSE" else r) for t, r in RATES.items() if t in coalition}
    return sorted(((t, i / r) for t, r in rates.items() for i in range(2 * r)), key=lambda a: a[1])


async def trial(coalition, flood, log, upstream, model, max_tokens, prompt_words):
    async with backend_for(upstream) as backend:
        config = replace(load_config(ROOT / "configs/gateway.yaml"), upstream_url=backend, log_path=log,
                         group_limits={})
        async with serve(create_app(config)) as gateway, aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit=0)) as client:
            start = perf_counter()

            async def send(tenant, at):
                await asyncio.sleep(max(0, start + at - perf_counter()))
                sent = perf_counter()
                body = {"prompt": f"request {uuid4().hex} " + " ".join(["fixture"] * prompt_words),
                        "max_tokens": max_tokens, "stream": True,
                        **({"ignore_eos": True, "model": model} if model else {})}
                first = None
                async with client.post(gateway + "/v1/completions", headers={"X-Group": tenant}, json=body) as resp:
                    async for line in resp.content:
                        if first is None and line.startswith(b"data:") and b"[DONE]" not in line:
                            first = perf_counter() - sent
                    return tenant, resp.status, first

            done = await asyncio.gather(*(send(t, at) for t, at in arrivals(coalition, flood)))
    out = {}
    for tenant in coalition:
        ttfts = [f for t, status, f in done if t == tenant and status == 200 and f is not None]
        offered = sum(t == tenant for t, *_ in done)
        out[tenant] = {"ttft_p95_s": float(np.percentile(ttfts, 95)) if ttfts else None,
                       "served": len(ttfts), "offered": offered}
    return out


async def run(out, upstream, model, floods, repeats, max_tokens, prompt_words):
    out.mkdir(parents=True, exist_ok=False)
    tenants = sorted(RATES)
    results = []
    for flood in floods:
        for size in range(1, len(tenants) + 1):
            for coalition in combinations(tenants, size):
                for repeat in range(1, repeats + 1):
                    row = await trial(coalition, flood, out / "gateway.jsonl", upstream, model, max_tokens, prompt_words)
                    results.append({"flood": flood, "coalition": list(coalition), "repeat": repeat, "groups": row})
                    print(json.dumps(results[-1]), flush=True)
    (out / "coalitions.json").write_text(json.dumps({"rates": RATES, "max_tokens": max_tokens,
                                                     "prompt_words": prompt_words, "results": results}, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--upstream", help="real vLLM base URL; default is the CPU mock")
    parser.add_argument("--model")
    parser.add_argument("--floods", type=int, nargs="+", default=[100, 300])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--max-tokens", type=int, default=128)
    parser.add_argument("--prompt-words", type=int, default=256)
    args = parser.parse_args(argv)
    if args.upstream and not args.model:
        parser.error("--upstream needs --model")
    asyncio.run(run(args.out, args.upstream, args.model, args.floods, args.repeats, args.max_tokens, args.prompt_words))


if __name__ == "__main__":
    main()
