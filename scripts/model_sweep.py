"""J4: does the simulator work for another model, after a short calibration of its step times?

Plan and pass rule: docs/evidence/model_sweep_prereg.md. First about 10 minutes of small probes give the seconds that one GPU step
costs with this model. The predictions are then written to predictions.json, before the first of the 12 test cells runs.

    python scripts/model_sweep.py --rehearse --out DIR      # against a stand-in for a faster model, about two minutes
    MODEL=<name> bash scripts/run_probe.sh model            # the real run on the DGX
"""
import argparse
import asyncio
import csv
from dataclasses import asdict, replace
import json
from pathlib import Path
import random
from statistics import mean, median
import sys
from uuid import uuid4

import numpy as np
from scipy.optimize import nnls

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200.loadtest import parse_kv_cache_tokens  # noqa: E402
from enginesim import Engine, closed_loop, measured_window, quantile  # noqa: E402
from scripts import probe_client as client  # noqa: E402
from stress.mock_vllm import loopback  # noqa: E402

READS = (1024, 2048, 3072, 4080)  # tokens in a step that only reads; each also with one token more
READ_REPEATS = 10
GENERATES = ((1, 64), (64, 64), (256, 64), (64, 1024), (128, 1024), (128, 2048))  # (requests, prompt)
GENERATE_OUTPUT, GENERATE_REPEATS = 512, 2
SHAPES = ((1024, 256), (2048, 128), (1536, 512), (2048, 640))
LOADS = (0.5, 1.0, 1.5)  # share of the KV cache that the requests in flight need
DURATION, SEED, MAX_SEQS = 240, 73, 2048
MEDIAN_ERROR = 0.15


async def calibrate(http, base, model, speed=1.0):
    """Median seconds for each kind of step: {tokens: seconds} and {(requests, prompt): seconds}."""
    rng = random.Random(SEED)
    order = [tokens + extra for tokens in READS for extra in (0, 1)] * READ_REPEATS
    rng.shuffle(order)
    reads, generates = {}, {}
    for tokens in [READS[0]] * 3 + order:
        ttft, _ = await client.ask(http, base, model, client.tokens(rng, tokens), 1, uuid4().hex)
        reads.setdefault(tokens, []).append(ttft * speed)
    reads[READS[0]] = reads[READS[0]][3:]  # without the warm-up
    for count, prompt in GENERATES * GENERATE_REPEATS:
        answers = await asyncio.gather(*(client.ask(http, base, model, client.tokens(rng, prompt), GENERATE_OUTPUT, uuid4().hex)
                                         for _ in range(count)))
        # The request that starts last generates beside nearly all the others and never beside a prompt.
        generates.setdefault((count, prompt), []).append(max(answers)[1] * speed)
    return {k: median(v) for k, v in reads.items()}, {k: mean(v) for k, v in generates.items()}


def fit(reads, generates, kv_tokens):
    """The simulator's constants for this model. What the probes cannot see scales with what they can."""
    old = Engine()
    aligned = {n: s - old.ingest_s - n * old.ingest_token_s for n, s in reads.items() if n % 4 == 0}
    (step, token), _ = nnls(np.array([(1, n) for n in aligned]), np.array(list(aligned.values())))
    if not token:
        raise ValueError("calibration failed: longer prompts did not take longer")
    unaligned = max(0.0, median((reads[n + 1] - reads[n] - token) / (n + 1) for n in READS))
    rows = [(1, count, count * (prompt + GENERATE_OUTPUT / 2)) for count, prompt in generates]
    # Scaled columns: the three costs differ by a factor of a million.
    scale = np.array((1, 1e-2, 1e-5))
    (base, request, context), _ = nnls(np.array(rows) * scale, np.array(list(generates.values())))
    reading = token / old.token_s
    return replace(old, kv_tokens=kv_tokens, max_num_seqs=MAX_SEQS, step_s=float(step), token_s=float(token),
                   unaligned_token_s=unaligned, slow_token_s=old.slow_token_s * unaligned / old.unaligned_token_s,
                   decode_s=old.decode_s * reading, decode_context_s=old.decode_context_s * reading,
                   generate_s=float(base * scale[0]), generate_request_s=float(request * scale[1]), context_s=float(context * scale[2]))


def schedule(kv_tokens):
    cells = [(prompt, output, round(load * kv_tokens / (prompt + output))) for prompt, output in SHAPES for load in LOADS]
    if max(clients for *_, clients in cells) > MAX_SEQS:
        raise ValueError(f"the model leaves room for more than {MAX_SEQS} requests: this plan does not fit it")
    random.Random(SEED).shuffle(cells)
    return cells


def predict(cell, engine, duration=DURATION):
    prompt, output, clients = cell
    results = closed_loop([(clients, prompt, output)], engine, duration=duration)
    return quantile((r.ttft for r in measured_window(results, 0, duration)), 0.95)


def score(predictions, measured):
    if [tuple(p["cell"]) for p in predictions] != [cell for cell, _ in measured]:
        raise ValueError("cells are missing: nothing is scored")
    cells = []
    for prediction, (_, ttft) in zip(predictions, measured):
        actual = quantile(ttft, 0.95)
        cells.append({**prediction, "actual_p95_s": actual, "error": abs(prediction["p95_s"] / actual - 1),
                      "error_uncalibrated": abs(prediction["uncalibrated_p95_s"] / actual - 1)})
    error = median(c["error"] for c in cells)
    return {"verdict": "PASS" if error <= MEDIAN_ERROR else "FAIL", "median_error": error,
            "median_error_uncalibrated": median(c["error_uncalibrated"] for c in cells), "cells": cells}


async def run(base, model, kv_tokens, out, speed=1.0, duration=DURATION):
    async with client.session() as http:
        reads, generates = await calibrate(http, base, model, speed)
        engine = fit(reads, generates, kv_tokens)
        plain = Engine(kv_tokens=kv_tokens, max_num_seqs=MAX_SEQS)
        predictions = [{"cell": cell, "p95_s": predict(cell, engine, duration), "uncalibrated_p95_s": predict(cell, plain, duration)}
                       for cell in schedule(kv_tokens)]
        record = {"model": model, "engine": asdict(engine), "reads_s": reads,
                  "generates_s": {f"{count}x{prompt}": seconds for (count, prompt), seconds in generates.items()},
                  "predictions": predictions}
        with (out / "predictions.json").open("x", encoding="utf-8") as file:
            json.dump(record, file, indent=2)
        measured = []
        with (out / "samples.csv").open("x", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(("prompt", "output", "clients", "ttft_s"))
            for row in predictions:
                prompt, output, clients = cell = row["cell"]
                ttft = [s * speed for s in await client.closed_loop(http, base, model, clients, prompt, output, duration / speed, SEED)]
                measured.append((cell, ttft))
                writer.writerows((*cell, seconds) for seconds in ttft)
                file.flush()
                print(f"cell {len(measured)}: {cell}, TTFT p95 {quantile(ttft, 0.95):.2f} s, predicted {row['p95_s']:.2f} s", flush=True)
    return score(predictions, measured)


async def rehearse(out):
    old = Engine()
    faster = replace(old, **{name: getattr(old, name) * factor for name, factor in {
        "step_s": .6, "token_s": .6, "unaligned_token_s": .3, "slow_token_s": .3, "decode_s": .6, "decode_context_s": .6,
        "generate_s": .5, "generate_request_s": .7, "context_s": .7}.items()})
    async with client.stand_in(faster, speed=5) as base:
        return await run(base, "stand-in", 150_000, out, speed=5, duration=20)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--rehearse", action="store_true")
    action.add_argument("--base", type=loopback)
    parser.add_argument("--model")
    parser.add_argument("--vllm-log", type=Path, help="gives the size of the KV cache")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    if args.rehearse:
        result = asyncio.run(rehearse(args.out))
    else:
        kv_tokens = parse_kv_cache_tokens(args.vllm_log) if args.vllm_log else None
        if not args.model or not kv_tokens:
            parser.error("--model and a --vllm-log that states the KV cache size are needed")
        if kv_tokens < 330_000:
            parser.error("the KV cache is too small for the calibration, which holds up to 327,680 tokens")
        try:
            schedule(kv_tokens)
        except ValueError as error:
            parser.error(str(error))
        result = asyncio.run(run(args.base, args.model, kv_tokens, args.out))
    result = {"source": "REHEARSAL, not a GPU" if args.rehearse else "vLLM", "model": args.model, **result}
    (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"{result['source']}: {result['verdict']}, median error {result['median_error']:.1%} (needs {MEDIAN_ERROR:.0%} or less; "
          f"{result['median_error_uncalibrated']:.0%} with the constants of Qwen3-32B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
