"""Does the simulator predict first-token latency when prompts share a cached beginning?

Plan, predictions and pass rule: docs/evidence/prefix_sweep_prereg.md. Requests arrive at random (Poisson) at times fixed by a
seed, so the simulator and the server see the same arrivals. Every cell has its own cache, filled by one request before it starts.

    python scripts/prefix_sweep.py --plan                   # the predictions
    python scripts/prefix_sweep.py --rehearse --out DIR     # against a stand-in for vLLM, about a minute
    bash scripts/run_probe.sh prefix                        # the real run on the DGX
"""
import argparse
import asyncio
import csv
import json
from pathlib import Path
import random
from statistics import median
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from enginesim import Engine, Request, quantile, simulate  # noqa: E402
from scripts import probe_client as client  # noqa: E402
from stress.mock_vllm import loopback  # noqa: E402

# (prompt, output): requests per second. The third rate is above what the server can do without the cache.
SHAPES = {(1024, 128): (3, 5, 8), (2048, 256): (1.5, 2.5, 4), (3072, 128): (1.2, 2, 4)}
SHARES = (0, 0.5, 0.75)
DURATION, SEED = 150, 71
MEDIAN_ERROR = 0.20
HIT_TOLERANCE = 0.03


def schedule():
    cells = [(shape, share, rate) for shape, rates in SHAPES.items() for rate in rates for share in SHARES
             if rate != rates[2] or share == 0.75]
    random.Random(SEED).shuffle(cells)
    return cells


def predict(cell, *, cached=True, engine=Engine()):
    (prompt, output), share, rate = cell
    results = simulate([Request(at, prompt, output, cached=int(prompt * share) if cached else 0)
                        for at in client.arrivals(rate, DURATION, SEED)], engine)
    ttft = [r.ttft for r in results]
    return quantile(ttft, 0.5), quantile(ttft, 0.95)


async def run_cell(http, base, model, cell, speed=1.0, duration=DURATION):
    (prompt, output), share, rate = cell
    rng, salt, shared = random.Random(repr(cell)), uuid4().hex, int(prompt * share)
    prefix = client.tokens(rng, shared)
    times = [at / speed for at in client.arrivals(rate, duration, SEED)]
    prompts = [prefix + client.tokens(rng, prompt - shared) for _ in times]
    await client.ask(http, base, model, prefix + client.tokens(rng, prompt - shared), 1, salt)
    queries, hits = await client.cache_counters(http, base)
    ttft = await client.open_loop(http, base, model, times, prompts, output, salt)
    after = await client.cache_counters(http, base)
    return [seconds * speed for seconds in ttft], (after[1] - hits) / (after[0] - queries)


async def measure(base, model, save, speed=1.0, duration=DURATION, cells=None):
    async with client.session() as http:
        cells = cells or schedule()
        await run_cell(http, base, model, cells[0], speed, min(duration, 20))  # warm-up, not recorded
        for cell in cells:
            save(cell, *await run_cell(http, base, model, cell, speed, duration))


def score(rows):
    """`rows`: (cell, measured TTFTs, measured share of prompt tokens found in the cache)."""
    if sorted(cell for cell, _, _ in rows) != sorted(schedule()):
        raise ValueError("cells are missing: nothing is scored")
    cells = []
    for cell, ttft, hit in rows:
        actual, (_, predicted), (_, blind) = quantile(ttft, 0.95), predict(cell), predict(cell, cached=False)
        cells.append({"prompt": cell[0][0], "output": cell[0][1], "shared": cell[1], "rate": cell[2], "hit_share": hit,
                      "actual_p95_s": actual, "predicted_p95_s": predicted, "error": abs(predicted / actual - 1),
                      "error_without_cache": abs(blind / actual - 1)})
    wrong_hits = [c for c in cells if abs(c["hit_share"] - c["shared"]) > HIT_TOLERANCE]
    cached = [c for c in cells if c["shared"]]
    error = median(c["error"] for c in cached)
    return {"verdict": "INVALID" if wrong_hits else "PASS" if error <= MEDIAN_ERROR else "FAIL", "median_error": error,
            "median_error_without_cache": median(c["error_without_cache"] for c in cached),
            "median_error_uncached_cells": median(c["error"] for c in cells if not c["shared"]), "cells": cells}


async def rehearse(save):
    async with client.stand_in(speed=10) as base:
        await measure(base, "stand-in", save, speed=10, duration=20)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true")
    action.add_argument("--rehearse", action="store_true")
    action.add_argument("--base", type=loopback)
    parser.add_argument("--model", default="Qwen/Qwen3-32B-FP8")
    parser.add_argument("--vllm-log", type=Path, help="not used here; every probe is started in the same way")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.plan:
        print("| Prompt | Output | Shared | Requests/s | TTFT p50 (s) | TTFT p95 (s) | p95 if the cache did nothing (s) |\n"
              "|---:|---:|---:|---:|---:|---:|---:|")
        for cell in sorted(schedule(), key=lambda c: (c[0], c[2], c[1])):
            (prompt, output), share, rate = cell
            p50, p95 = predict(cell)
            print(f"| {prompt} | {output} | {share:.0%} | {rate} | {p50:.2f} | {p95:.2f} | {predict(cell, cached=False)[1]:.2f} |")
        return 0
    if args.out is None:
        parser.error("--out is needed")
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    with (args.out / "samples.csv").open("x", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(("prompt", "output", "shared", "rate", "hit_share", "ttft_s"))

        def save(cell, ttft, hit):
            rows.append((cell, ttft, hit))
            writer.writerows((*cell[0], cell[1], cell[2], hit, seconds) for seconds in ttft)
            file.flush()
            print(f"cell {len(rows)}: {cell}, hit share {hit:.2f}, TTFT p95 {quantile(ttft, 0.95):.2f} s", flush=True)
        asyncio.run(rehearse(save) if args.rehearse else measure(args.base, args.model, save))
    result = {"source": "REHEARSAL, not a GPU" if args.rehearse else "vLLM", **score(rows)}
    (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"{result['source']}: {result['verdict']}, median error {result['median_error']:.1%} on cells with a shared beginning "
          f"(needs {MEDIAN_ERROR:.0%} or less; {result['median_error_without_cache']:.0%} if the cache is ignored)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
