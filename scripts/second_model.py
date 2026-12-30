"""Is the twin right for a second model, Qwen3-30B-A3B-FP8, once its step times are calibrated? The repeat of J4 on new cases.

Plan, predictions and pass marks of this second run: docs/evidence/second_model_repeat_prereg.md.

    python scripts/second_model.py --plan                       # the 18 cells and the predictions, before the run
    python scripts/second_model.py --rehearse --out DIR         # against a stand-in, about three minutes, judges nothing
    python scripts/second_model.py --base URL --model NAME --vllm-log LOG --out DIR [--resume]     # what scripts/second_model.sh runs

Part 1 measures step times for about 10 minutes, now also of steps that read a prompt beside generating requests, and writes
predictions from them to calibration.json. Part 2 measures the 18 cells. A finished part or cell is never measured again.

`--quick` runs the third test: the repaired quick calibration on 12 new cells. Plan: docs/evidence/quick_calibration_prereg.md.
"""
import argparse
import asyncio
from dataclasses import asdict, replace
import json
import math
from pathlib import Path
import random
from statistics import median
import sys
from time import perf_counter, time
from uuid import uuid4

import numpy as np
from scipy.optimize import nnls

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from b200.loadtest import parse_kv_cache_tokens  # noqa: E402
from enginesim import Engine, Request, closed_loop, measured_window, quantile, simulate  # noqa: E402
from scripts import model_sweep as j4, probe_client as client  # noqa: E402
from stress.mock_vllm import loopback  # noqa: E402

MODEL = "Qwen/Qwen3-30B-A3B-FP8"
FROZEN = Engine(**json.loads((ROOT / "configs/engine_qwen3_30b_a3b.json").read_text(encoding="utf-8"))["engine"])
DURATION, SEED, SHAPES, CACHE_TOLERANCE = 240, 89, 6, 0.02
FIRST_RUN = ((689, 240), (810, 94), (822, 555), (881, 460), (1140, 99), (1494, 191))  # Seed 83, second_model_prereg.md: these are used up.
SECOND_RUN = ((440, 259), (493, 167), (840, 65), (978, 603), (1437, 143), (1559, 350))  # Seed 89, second_model_repeat_prereg.md
QUICK_SEED = 97
AFTER_FAILURE_S = 15  # vLLM drops the requests that were stopped with the cell
CLIENT_LOADS = ((0.5, 1.0), (1.0, 1.5))  # share of the KV cache that the requests in flight need, one from each range
RATES = ((0.3, 0.7), (0.7, 1.1))  # share of the highest simulated rate; the shapes take turns. Overload starts near 0.8
ENOUGH = 200  # finished requests, for a p95
LIMITS = {"frozen": {"clients": 0.10, "random": 0.20}, "short": {"clients": 0.15, "random": 0.20}}  # median error
QUICK_LIMITS = {"quick": LIMITS["short"]}
BESIDE = ((128, 512), (384, 512), (384, 1536))  # (generating requests, their prompt) ...
BESIDE_READS, BESIDE_OUTPUT, BESIDE_REPEATS = (512, 2048), 800, 2  # ... while single prompts of these lengths are read


def ttfts(cell, engine, duration=DURATION):
    shape = cell["prompt"], cell["output"]
    if cell["kind"] == "clients":
        return [r.ttft for r in measured_window(closed_loop([(cell["level"], *shape)], engine, duration=duration), 0, duration)]
    return [r.ttft for r in simulate([Request(t, *shape) for t in client.arrivals(cell["level"], duration, cell.get("seed", SEED))], engine)]


def predict(cell, engine, duration=DURATION):
    return quantile(ttfts(cell, engine, duration), 0.95)


def schedule(quick=False):
    """Six shapes that nobody measured with this model, drawn by a fixed seed. Only request counts are looked at.

    Three loads each. The quick test has two: a rate, and one of the two ranges of clients in turn."""
    seed = QUICK_SEED if quick else SEED
    rng, cells, taken = random.Random(seed), [], {*j4.SHAPES, *FIRST_RUN, *(SECOND_RUN if quick else ())}

    def draw(kind, shape, level):
        while True:
            cell = {"kind": kind, "prompt": shape[0], "output": shape[1], "level": level(), **({"seed": seed} if quick else {})}
            if (kind == "random" or cell["level"] <= j4.MAX_SEQS) and len(ttfts(cell, FROZEN)) >= ENOUGH:
                return cell

    while len(cells) < (2 if quick else 3) * SHAPES:
        shape = tuple(round(math.exp(rng.uniform(math.log(low), math.log(high)))) for low, high in ((384, 2048), (64, 640)))
        full = FROZEN.kv_tokens / sum(shape)
        if shape in taken or 1.1 * full > j4.MAX_SEQS:  # A smaller shape cannot fill the cache with 2,048 requests.
            continue
        taken.add(shape)
        cells += [draw("clients", shape, lambda: round(rng.uniform(*load) * full)) for load in (CLIENT_LOADS[len(taken) % 2:][:1] if quick else CLIENT_LOADS)]
        highest = max(len(ttfts({"kind": "clients", "prompt": shape[0], "output": shape[1], "level": round(load * full)}, FROZEN))
                      for load in (0.25, 0.5, 0.75, 1.0)) / DURATION
        cells.append(draw("random", shape, lambda: round(rng.uniform(*RATES[len(taken) % 2]) * highest, 2)))
    rng.shuffle(cells)
    return cells


async def read_beside(http, base, model, count, prompt, speed):
    """Read single prompts while `count` requests generate. Returns (tokens read, context beside them, seconds) for each one."""
    rng = random.Random(SEED + count + prompt)
    began, rows, probes = {}, [], []

    async def generate(index):
        began[index] = perf_counter()
        ttft, gap = await client.ask(http, base, model, client.tokens(rng, prompt), BESIDE_OUTPUT, uuid4().hex)
        rows.append((began[index] + ttft, gap, perf_counter()))
    tasks = [asyncio.create_task(generate(index)) for index in range(count)]
    try:
        while not any(task.done() for task in tasks):
            size = rng.choice(BESIDE_READS) + rng.randrange(4)
            start = perf_counter()
            seconds, _ = await client.ask(http, base, model, client.tokens(rng, size), 1, uuid4().hex)
            probes.append((size, start, seconds))
            await asyncio.sleep(rng.uniform(0.02, 0.06) / speed)
    finally:
        await asyncio.gather(*tasks)
    everyone, first_end = max(first for first, _, _ in rows), min(end for _, _, end in rows)
    return [(size, sum(prompt + (start - first) / gap for first, gap, _ in rows), seconds * speed)
            for size, start, seconds in probes if start > everyone and start + seconds < first_end]


def fit(reads, generates, beside, kv_tokens):
    """The constants of J4's calibration, but the cost of reading beside generating requests is measured and not scaled.

    A prompt waits for the end of the current step, half a step on average. Then one step reads it."""
    engine = j4.fit(reads, generates, kv_tokens)
    engine = replace(engine, slow_token_s=engine.unaligned_token_s, decode_s=0.0, decode_context_s=0.0)
    rows, extra = [], []
    for (count, _), measured in beside.items():
        for size, context, seconds in measured:
            wait = engine.ingest_s + size * engine.ingest_token_s + engine.step_time(0, count, context) / 2
            rows.append((count, context))
            extra.append(seconds - wait - engine.step_time(size, count, context))
    scale = np.array((1e-5, 1e-7))
    (request, context), _ = nnls(np.array(rows) * scale, np.array(extra))
    return replace(engine, decode_s=float(request * scale[0]), decode_context_s=float(context * scale[1]))


def without_delay(engine):
    """The repair of the quick calibration. The probes beside generating requests wait for a first token that comes out together with
    one token of each of the others. `fit` takes the time to send those for work of the step. On 28 December 2026 that made this cost 4 times too large.
    A generating request has the same work of its own in both kinds of step. Without prompts, its cost was measured cleanly."""
    return replace(engine, decode_s=max(0.0, engine.generate_request_s - engine.token_s))


async def calibrate(http, base, model, kv_tokens, speed):
    reads, generates = await j4.calibrate(http, base, model, speed)
    beside = {pair: [row for _ in range(BESIDE_REPEATS) for row in await read_beside(http, base, model, *pair, speed)] for pair in BESIDE}
    if min(map(len, beside.values())) < 10:
        raise RuntimeError("too few prompts were read beside generating requests")
    return fit(reads, generates, beside, kv_tokens), {
        "reads_s": reads, "generates_s": {f"{count}x{prompt}": s for (count, prompt), s in generates.items()},
        "beside": {f"{count}x{prompt}": rows for (count, prompt), rows in beside.items()}}


async def measure(http, base, model, cell, duration, speed):
    prompt, output, level, seed = cell["prompt"], cell["output"], cell["level"], cell.get("seed", SEED)
    if cell["kind"] == "clients":
        found = await client.closed_loop(http, base, model, level, prompt, output, duration / speed, seed)
    else:
        rng, times = random.Random(seed), client.arrivals(level, duration, seed)
        found = await client.open_loop(http, base, model, [t / speed for t in times], [client.tokens(rng, prompt) for _ in times], output, uuid4().hex)
    return [seconds * speed for seconds in found]


def verdict(cells, limits=LIMITS):
    """cells: {**cell, "actual_p95_s", "predicted_p95_s": {name: seconds}}. A cell that failed has an actual p95 of None: an error of 100%."""
    def error(cell, name):
        return abs(cell["predicted_p95_s"][name] / cell["actual_p95_s"] - 1) if cell["actual_p95_s"] else 1.0
    result = {"cells": cells, "failed_cells": sum(cell["actual_p95_s"] is None for cell in cells)}
    for name in cells[0]["predicted_p95_s"]:
        errors = {kind: median(error(cell, name) for cell in cells if cell["kind"] == kind) for kind in ("clients", "random")}
        result[name] = {"median_error": errors}
        if name in limits:
            result[name] |= {"limits": limits[name], "verdict": "PASS" if all(errors[kind] <= limit for kind, limit in limits[name].items()) else "FAIL"}
    return result


def write(path, data):
    part = path.with_suffix(".part")
    part.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    part.replace(path)


def drop_disturbed(out):
    """scripts/second_model.sh notes when it saw someone else on the GPU. What ended just before that may be disturbed too."""
    seen = [int(line) for line in (out / "disturbed").read_text(encoding="utf-8").split()] if (out / "disturbed").exists() else []
    for path in [out / "calibration.json", *out.glob("cell-*.json")]:
        if path.exists() and any(0 <= moment - json.loads(path.read_text(encoding="utf-8"))["ended"] <= 15 for moment in seen):
            path.rename(path.with_suffix(".disturbed"))


async def run(base, model, kv_tokens, out, cells, duration=DURATION, speed=1.0, quick=False):
    j4_engine = Engine(**json.loads((ROOT / "configs/engine_qwen3_30b_a3b.json").read_text(encoding="utf-8"))["j4_engine"])
    async with client.session() as http:
        if not (out / "calibration.json").exists():
            engine, probes = await calibrate(http, base, model, kv_tokens, speed)
            # The published predictions hold for the cache of J4. Only the rehearsal has another one.
            size = {} if abs(kv_tokens / FROZEN.kv_tokens - 1) <= CACHE_TOLERANCE else {"kv_tokens": kv_tokens}
            predictions = [{name: predict(cell, e, duration) for name, e in (
                ("frozen", replace(FROZEN, **size)), ("short", engine), ("j4", replace(j4_engine, **size)),
                *([("quick", without_delay(engine))] if quick else []))} for cell in cells]
            write(out / "calibration.json", {"engine": asdict(engine), **probes, "cells": cells, "predictions_p95_s": predictions, "ended": time()})
        predictions = json.loads((out / "calibration.json").read_text(encoding="utf-8"))["predictions_p95_s"]
        for number, cell in enumerate(cells):
            path = out / f"cell-{number:02}.json"
            if path.exists():
                continue
            try:
                found, why = await measure(http, base, model, cell, duration, speed), None
            except (client.aiohttp.ClientError, RuntimeError, ValueError, TimeoutError) as error:
                async with http.get(base + "/health") as response:  # A dead server ends the round; the cell is measured again.
                    response.raise_for_status()
                found, why = [], repr(error)
                await asyncio.sleep(AFTER_FAILURE_S)
            write(path, {**cell, "ttft_s": found, "failed": why, "ended": time()})
            print(f"cell {number + 1} of {len(cells)}: {cell}, {why or f'TTFT p95 {quantile(found, 0.95):.2f} s'}, predicted {predictions[number]['quick' if quick else 'frozen']:.2f} s", flush=True)
    rows = []
    for number, cell in enumerate(cells):
        found = json.loads((out / f"cell-{number:02}.json").read_text(encoding="utf-8"))["ttft_s"]
        rows.append({**cell, "requests": len(found), "actual_p95_s": quantile(found, 0.95) if found else None, "predicted_p95_s": predictions[number]})
    return verdict(rows, QUICK_LIMITS if quick else LIMITS)


async def rehearse(out, quick):
    faster = replace(FROZEN, kv_tokens=150_000, decode_context_s=3e-7)
    cells = [{"kind": "clients", "prompt": 700, "output": 90, "level": 60}, {"kind": "random", "prompt": 700, "output": 90, "level": 8.0}]
    async with client.stand_in(faster, speed=2) as base:
        return await run(base, "stand-in", 150_000, out, cells, duration=20, speed=2, quick=quick)


def table(quick=False):
    record = json.loads((ROOT / "configs/engine_qwen3_30b_a3b.json").read_text(encoding="utf-8"))
    engine = without_delay(Engine(**record["short_engine"])) if quick else FROZEN
    lines = ["| Prompt | Output | Load | Clients or requests/s | TTFT p95 (s) |", "|---:|---:|---|---:|---:|"]
    for cell in sorted(schedule(quick), key=lambda c: (c["prompt"], c["kind"], c["level"])):
        lines.append(f"| {cell['prompt']} | {cell['output']} | {cell['kind']} | {cell['level']} | {predict(cell, engine):.2f} |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true")
    action.add_argument("--rehearse", action="store_true")
    action.add_argument("--base", type=loopback)
    parser.add_argument("--model")
    parser.add_argument("--vllm-log", type=Path, help="gives the size of the KV cache")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--resume", action="store_true", help="go on with what a stopped start did not finish")
    parser.add_argument("--quick", action="store_true", help="the test of the repaired quick calibration")
    args = parser.parse_args(argv)
    if args.plan:
        print(table(args.quick))
        return 0
    if args.out is None:
        parser.error("--out is needed")
    args.out.mkdir(parents=True, exist_ok=True)
    if (args.out / "result.json").exists() or not args.resume and (args.out / "calibration.json").exists():
        parser.error(f"{args.out} holds an earlier run: use --resume to finish it, or a new folder")
    if args.rehearse:
        result = asyncio.run(rehearse(args.out, args.quick))
    else:
        kv_tokens = parse_kv_cache_tokens(args.vllm_log) if args.vllm_log else None
        if args.model != MODEL or not kv_tokens or abs(kv_tokens / FROZEN.kv_tokens - 1) > CACHE_TOLERANCE:
            parser.error(f"INVALID: the predictions hold only for {MODEL} with a KV cache of {FROZEN.kv_tokens} tokens, not {kv_tokens}")
        drop_disturbed(args.out)
        result = asyncio.run(run(args.base, args.model, kv_tokens, args.out, schedule(args.quick), quick=args.quick))
    write(args.out / "result.json", {"source": "REHEARSAL, not a GPU" if args.rehearse else "vLLM", "model": args.model, **result})
    for name in (["quick"] if args.quick else []) + ["frozen", "short", "j4"]:
        errors = result[name]["median_error"]
        print(f"{name}: {result[name].get('verdict', 'not judged')}, median error {errors['clients']:.1%} with fixed clients, {errors['random']:.1%} with random arrivals")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
