"""Does vLLM read a prompt several times slower when its token count is not a multiple of 4?

Plan, predictions and pass rule: docs/evidence/align_probe_prereg.md. Requests go one at a time to an idle server and ask
for one token, so one request is one GPU step with exactly the prompt's tokens. TTFT is then the time of that step.

    python scripts/align_probe.py --plan                    # the predictions
    python scripts/align_probe.py --rehearse --out DIR      # against a stand-in that has the predicted effect
    bash scripts/align_probe.sh                             # the real run on the DGX
"""
import argparse
import asyncio
import csv
import json
from pathlib import Path
import random
from statistics import median
import sys
from time import perf_counter
from uuid import uuid4

import aiohttp
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200.loadtest import read_completion_stream  # noqa: E402
from enginesim import Engine  # noqa: E402
from stress.mock_vllm import loopback, serve  # noqa: E402

BASES = (1024, 2048, 3072, 4080)  # all multiples of 16; the server's limit is 4096
OFFSETS = (0, 1, 2, 3, 4)
REPEATS, WARMUPS, SEED = 20, 3, 67
SLOW, NOTHING = 2.0, 1.2  # median slowdown over the aligned lengths: at least SLOW confirms, below NOTHING refutes


def predicted_s(tokens):
    return Engine().step_time(tokens, 0, 0)


def schedule():
    order = [base + offset for base in BASES for offset in OFFSETS] * REPEATS
    random.Random(SEED).shuffle(order)
    return [base for base in BASES for _ in range(WARMUPS)], order


async def ask(session, base, model, length, rng):
    body = {"model": model, "prompt": [rng.randint(1000, 30000) for _ in range(length)], "max_tokens": 1, "min_tokens": 1,
            "ignore_eos": True, "temperature": 0.0, "stream": True, "stream_options": {"include_usage": True},
            "cache_salt": uuid4().hex}
    start = perf_counter()
    async with session.post(base + "/v1/completions", json=body) as response:
        response.raise_for_status()
        _, ttft, _, _ = await read_completion_stream(response.content, start)
    return ttft


async def measure(base, model):
    warmups, order = schedule()
    rng = random.Random(SEED + 1)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
        for length in warmups:
            await ask(session, base, model, length, rng)
        return [(length, await ask(session, base, model, length, rng)) for length in order]


def score(samples):
    times = {}
    for length, seconds in samples:
        times.setdefault(length, []).append(seconds)
    if sorted(times) != sorted(b + o for b in BASES for o in OFFSETS) or {len(v) for v in times.values()} != {REPEATS}:
        raise ValueError("samples are missing: nothing is scored")
    middle = {length: median(values) for length, values in times.items()}
    slowdown = {}
    for base in BASES:
        aligned = (middle[base] + middle[base + 4]) / 2
        slowdown.update({base + offset: middle[base + offset] / aligned for offset in (1, 2, 3)})
    if min(slowdown.values()) >= SLOW:
        verdict = "CONFIRMED"
    else:
        verdict = "REFUTED" if max(slowdown.values()) < NOTHING else "MIXED"
    return {"verdict": verdict, "median_ttft_s": middle, "slowdown": slowdown,
            "predicted_ttft_s": {length: predicted_s(length) for length in middle}}


def stand_in(slow=True):
    async def generate(request):
        length = len((await request.json())["prompt"])
        await asyncio.sleep(predicted_s(length if slow else length // 4 * 4) / 10)
        return web.Response(text='data: {"choices":[{"text":"x"}]}\n\ndata: [DONE]\n\n', content_type="text/event-stream")

    app = web.Application()
    app.router.add_post("/v1/completions", generate)
    return app


async def rehearse():
    async with serve(stand_in()) as base:
        return await measure(base, "stand-in")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true")
    action.add_argument("--rehearse", action="store_true")
    action.add_argument("--base", type=loopback)
    parser.add_argument("--model", default="Qwen/Qwen3-32B-FP8")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.plan:
        print("| Prompt tokens | +0 | +1 | +2 | +3 | +4 | Slowdown |\n|---:|---:|---:|---:|---:|---:|---:|")
        for base in BASES:
            row = [predicted_s(base + offset) for offset in OFFSETS]
            print(f"| {base} | " + " | ".join(f"{s:.3f}" for s in row) + f" | {row[2] / ((row[0] + row[4]) / 2):.1f}x |")
        return 0
    if args.out is None:
        parser.error("--out is needed")
    args.out.mkdir(parents=True, exist_ok=True)
    if (args.out / "samples.csv").exists():
        parser.error("this directory already holds a run")
    samples = asyncio.run(rehearse() if args.rehearse else measure(args.base, args.model))
    with (args.out / "samples.csv").open("w", encoding="utf-8", newline="") as file:
        csv.writer(file).writerows([("prompt_tokens", "ttft_s"), *samples])
    result = {"source": "REHEARSAL, not a GPU" if args.rehearse else "vLLM", **score(samples)}
    (args.out / "align_probe.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"{result['source']}: {result['verdict']}, slowdown {min(result['slowdown'].values()):.2f}x to "
          f"{max(result['slowdown'].values()):.2f}x")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
