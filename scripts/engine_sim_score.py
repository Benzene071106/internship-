"""Predict or score the engine simulator on tier F (J7) and tier G (J8). Plan: docs/evidence/engine_sim_prereg.md.

--plan prints the predictions. With a sweep directory it scores that sweep once. No constant is fitted here.
"""
import argparse
import csv
import json
import math
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200.loadtest import poisson_schedule  # noqa: E402
from enginesim import Engine, Request, closed_loop, measured_window, quantile, simulate  # noqa: E402
from scripts.gpu_alone import require_alone  # noqa: E402

DURATION = 240
STARTUP_KV = 443_536
F_SHAPES = ((2048, 576), (384, 640), (1024, 448), (1792, 192), (768, 256))
LOADS = (0.5, 0.75, 1.0, 1.5, 2.0)
G_SEED = 61
# Highest closed-loop requests per second. Tier G's two sealed shapes are left out on purpose.
G_SHAPES = {(256, 64): 27.25, (256, 512): 12.43, (2048, 64): 5.04, (2048, 512): 3.21}
G_FRACTIONS = (0.2, 0.4, 0.6, 0.8, 0.9)
BAR = {"F": 0.10, "G": 0.20}


def closed(shape, clients, kv_tokens):
    results = closed_loop([(clients, *shape)], Engine(kv_tokens=kv_tokens), duration=DURATION)
    return quantile((r.ttft for r in measured_window(results, 0, DURATION)), 0.95)


def random_arrivals(shape, rate, kv_tokens, seed=G_SEED):
    requests = [Request(offset, *shape) for offset, _ in poisson_schedule(rate, DURATION, seed)]
    return quantile((r.ttft for r in simulate(requests, Engine(kv_tokens=kv_tokens))), 0.95)


def cells(tier, kv_tokens):
    """Yield (shape, load or fraction, clients or rate, predicted TTFT p95)."""
    if tier == "F":
        for shape in F_SHAPES:
            for load in LOADS:
                target = load * kv_tokens / sum(shape)
                clients = math.ceil(target) if load == 2 else math.floor(target + 0.5)
                yield shape, load, clients, closed(shape, clients, kv_tokens)
    else:
        for shape, most in G_SHAPES.items():
            for fraction in G_FRACTIONS:
                rate = round(fraction * most, 2)
                yield shape, fraction, rate, random_arrivals(shape, rate, kv_tokens)


def score(sweep):
    manifest = json.loads((sweep / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    tier, recorded = manifest["settings"]["tier"], manifest["cells"]
    if (tier not in BAR or manifest["status"] != "COMPLETE" or "reason" in manifest
            or any(cell["status"] != "complete" for cell in recorded.values())):
        raise ValueError("needs a COMPLETE tier F or tier G sweep: nothing is scored")
    require_alone(sweep)
    actual = {}
    for cell in recorded.values():
        shape, level = tuple(cell["shape"]), cell["rate"] if tier == "G" else cell["concurrency"]
        if tier == "G" and shape not in G_SHAPES:
            continue  # sealed: not opened here
        with (sweep / cell["point"]).open(encoding="utf-8-sig", newline="") as file:
            row, = csv.DictReader(file)
        actual[shape, level] = float(row["ttft_p95_s_client"])
    rows = [{"shape": shape, "load": load, "level": level, "predicted_p95_s": predicted,
             "actual_p95_s": actual.pop((shape, level))}
            for shape, load, level, predicted in cells(tier, manifest["kv_cache_tokens"])]
    if actual:
        raise ValueError(f"cells without a prediction: {sorted(actual)}")
    for row in rows:
        row["ape"] = abs(row["predicted_p95_s"] / row["actual_p95_s"] - 1)
    error = median(row["ape"] for row in rows)
    return {"tier": tier, "verdict": "PASS" if error <= BAR[tier] else "FAIL", "median_ape": error, "bar": BAR[tier],
            "median_predicted_over_actual": median(r["predicted_p95_s"] / r["actual_p95_s"] for r in rows), "cells": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sweep", type=Path, nargs="?")
    parser.add_argument("--plan", choices=("F", "G"))
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    if args.plan:
        print("| Prompt | Output | Load | Clients or requests/s | Predicted TTFT p95 (s) |\n|---:|---:|---:|---:|---:|")
        for (prompt, output), load, level, predicted in cells(args.plan, STARTUP_KV):
            print(f"| {prompt} | {output} | {load} | {level} | {predicted:.2f} |")
        return 0
    if args.sweep is None:
        parser.error("give a sweep directory or --plan")
    result = score(args.sweep)
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Engine simulator, tier {result['tier']}: {result['verdict']}, median TTFT p95 error "
          f"{result['median_ape']:.4f} (bar {result['bar']}, n={len(result['cells'])})")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
