"""F1 v2: first-token latency from the engine simulator, for a fixed number in flight or for random arrivals.

F1 v1 (`f1_nested`, frozen in configs/f1_deployment_lock.json) draws a curve through one closed-loop sweep. It has no idea
of an arrival, so it cannot answer "what happens at 10 requests per second?". F1 v2 runs `enginesim` instead.

* Fixed number in flight: the simulated TTFT p95 times a small correction, fitted on the 65 measured B200 cells of
  docs/evidence/f2_v3_dev_cells.csv. The band is the 5th to 95th percentile of its leave-one-shape-out errors.
* Random (Poisson) arrivals: the simulated value as it is. No clean cell with random arrivals has been measured yet, so
  the closed-loop correction is not applied and the band only covers the luck of the arrivals.

    python -m twin.f1_sim --prompt 1024 --output 256 --concurrency 200
    python -m twin.f1_sim --prompt 1024 --output 256 --rate 4
    python -m twin.f1_sim --evaluate            # leave-one-shape-out check on the 65 cells
    python -m twin.f1_sim --lock-out configs/f1_sim_lock.json
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import asdict, dataclass, replace
from functools import partial
import json
import math
from pathlib import Path
import random
import re
from statistics import mean, median

import numpy as np

from enginesim import Engine, Request, closed_loop, measured_window, quantile, simulate

ROOT = Path(__file__).resolve().parents[1]
CELLS = ROOT / "docs/evidence/f2_v3_dev_cells.csv"
LOCK = ROOT / "configs/f1_sim_lock.json"
RIDGE = 1.0
DURATION_S = 240.0  # what b200/loadtest.py measures per cell
SEEDS = tuple(range(1, 9))
FITTED = {"prompt": (384, 2048), "output": (64, 640), "load": (0.49, 2.01)}


@dataclass(frozen=True)
class Cell:
    tier: str
    prompt: int
    output: int
    concurrency: int
    actual: float
    v1: float

    @property
    def shape(self):
        return self.prompt, self.output


@dataclass(frozen=True)
class Prediction:
    p50_s: float
    p95_s: float
    low_s: float   # band around p95
    high_s: float
    load: float    # share of the KV cache that the requests in flight need when finished
    warnings: tuple[str, ...]


def load_cells(path=CELLS):
    """The measured closed-loop cells. Repeats of a cell are averaged."""
    groups = {}
    with path.open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            groups.setdefault((row["tier"], row["shape"], int(row["c"])), []).append(row)
    return [Cell(tier, *map(int, re.fullmatch(r"p(\d+)_o(\d+)", shape).groups()), c,
                 mean(float(row["actual_p95_s"]) for row in rows), float(rows[0]["pred_p95_s"]))
            for (tier, shape, c), rows in groups.items()]


def closed_ttft(prompt, output, concurrency, engine):
    results = closed_loop([(concurrency, prompt, output)], engine, duration=DURATION_S)
    return [r.ttft for r in measured_window(results, 0, DURATION_S)]


def poisson_ttft(prompt, output, rate, engine, seed, duration=DURATION_S):
    """TTFT in order of arrival. The server starts empty, as in a load test cell."""
    rng, now, requests = random.Random(seed), 0.0, []
    while (now := now + rng.expovariate(rate)) < duration:
        requests.append(Request(now, prompt, output))
    if not requests:
        raise ValueError("the rate is too low for one arrival in the measured time")
    return [r.ttft for r in sorted(simulate(requests, engine), key=lambda r: r.request.arrival)]


def features(prompt, output, load):
    return [1.0, math.log(prompt / 1024), math.log(output / 256), min(load, 1) - 1, max(load, 1) - 1]


def load_of(prompt, output, concurrency, engine):
    return concurrency * (prompt + output) / engine.kv_tokens


def fit_correction(rows, engine):
    """rows: (Cell, simulated p95). Ridge fit of log(measured / simulated); the constant is not penalised."""
    x = np.array([features(*cell.shape, load_of(*cell.shape, cell.concurrency, engine)) for cell, _ in rows])
    y = np.log([cell.actual / simulated for cell, simulated in rows])
    penalty = math.sqrt(RIDGE) * np.eye(x.shape[1])
    penalty[0, 0] = 0
    return np.linalg.lstsq(np.vstack((x, penalty)), np.r_[y, np.zeros(x.shape[1])], rcond=None)[0]


def correction(coefficients, prompt, output, load):
    return math.exp(float(np.dot(features(prompt, output, load), coefficients)))


def _simulated_p95(cell, engine):
    return quantile(closed_ttft(*cell.shape, cell.concurrency, engine), 0.95)


def simulate_cells(cells, engine):
    with ProcessPoolExecutor() as pool:
        return list(zip(cells, pool.map(partial(_simulated_p95, engine=engine), cells)))


def held_out(rows, engine, group=lambda cell: cell.shape):
    """(Cell, raw simulator, corrected) where the correction never saw the group that the cell belongs to."""
    out = []
    for name in sorted({group(cell) for cell, _ in rows}):
        fitted = fit_correction([row for row in rows if group(row[0]) != name], engine)
        out += [(cell, raw, raw * correction(fitted, *cell.shape, load_of(*cell.shape, cell.concurrency, engine)))
                for cell, raw in rows if group(cell) == name]
    return out


def build_lock(rows, engine):
    checked = held_out(rows, engine)
    band = np.quantile([math.log(cell.actual / corrected) for cell, _, corrected in checked], (0.05, 0.95))
    return {"model": "f1-sim-v2", "engine": asdict(engine), "ridge": RIDGE,
            "correction": [round(float(v), 6) for v in fit_correction(rows, engine)],
            "band": [round(math.exp(v), 4) for v in band],
            "leave_one_shape_out_median_ape": round(median(abs(c / cell.actual - 1) for cell, _, c in checked), 4)}


def predict(prompt, output, *, concurrency=None, rate=None, lock=None, kv_tokens=None, max_num_seqs=None):
    """TTFT for one workload. Give either `concurrency` (requests always in flight) or `rate` (requests per second)."""
    if (concurrency is None) == (rate is None):
        raise ValueError("give either concurrency or rate")
    if min(prompt, output) < 1 or not (concurrency or rate) or (concurrency or rate) < 0 or not math.isfinite(concurrency or rate):
        raise ValueError("prompt, output and load must be positive")
    lock = lock or json.loads(LOCK.read_text(encoding="utf-8"))
    engine = Engine(**lock["engine"])
    engine = replace(engine, kv_tokens=kv_tokens or engine.kv_tokens, max_num_seqs=max_num_seqs or engine.max_num_seqs)
    warnings = [f"{name} is outside the measured range {low} to {high}"
                for name, value in (("prompt", prompt), ("output", output))
                for low, high in [FITTED[name]] if not low <= value <= high]
    if concurrency is not None:
        load = load_of(prompt, output, concurrency, engine)
        low, high = FITTED["load"]
        if not low <= load <= high:
            warnings.append(f"load {load:.2f} is outside the measured range {low} to {high}")
        factor = correction(lock["correction"], prompt, output, min(max(load, low), high))
        ttft = closed_ttft(prompt, output, concurrency, engine)
        p95 = quantile(ttft, 0.95) * factor
        return Prediction(quantile(ttft, 0.5) * factor, p95, p95 * lock["band"][0], p95 * lock["band"][1], load, tuple(warnings))

    warnings.append("random arrivals: not yet checked against a clean B200 run")
    runs = [poisson_ttft(prompt, output, rate, engine, seed) for seed in SEEDS]
    p95 = [quantile(run, 0.95) for run in runs]
    halves = [(median(run[:len(run) // 2 or 1]), median(run[len(run) // 2:])) for run in runs]
    if median(second for _, second in halves) > 1 + 2 * median(first for first, _ in halves):
        warnings.append(f"overload: the queue keeps growing, so the value holds only for a run of {DURATION_S:.0f} s")
    return Prediction(median(quantile(run, 0.5) for run in runs), median(p95), min(p95), max(p95), math.nan, tuple(warnings))


def evaluate(rows, engine):
    lines = []
    checked = held_out(rows, engine)
    by_tier = held_out(rows, engine, lambda cell: cell.tier)
    def row(name, pairs):
        errors = [abs(p / a - 1) for a, p in pairs]
        lines.append(f"| {name} | {median(errors):.1%} | {mean(errors):.1%} | {sum(e <= 0.3 for e in errors)} of {len(errors)} |")
    lines += ["| Model | Median error | Mean error | Cells within 30% |", "|---|---:|---:|---:|"]
    row("F1 v1 (frozen, never saw these cells)", [(c.actual, c.v1) for c, _, _ in checked])
    row("Simulator alone", [(c.actual, raw) for c, raw, _ in checked])
    row("F1 v2, shape left out", [(c.actual, p) for c, _, p in checked])
    row("F1 v2, whole run left out", [(c.actual, p) for c, _, p in by_tier])
    lines += ["", "| Load | F1 v1 | Simulator alone | F1 v2, shape left out |", "|---|---:|---:|---:|"]
    for level in (0.5, 0.75, 1.0, 1.5, 2.0):
        part = [(c, raw, p) for c, raw, p in checked if abs(load_of(*c.shape, c.concurrency, engine) - level) < 0.05]
        lines.append(f"| {level} | " + " | ".join(f"{median(abs(value(r) / r[0].actual - 1) for r in part):.1%}"
                     for value in (lambda r: r[0].v1, lambda r: r[1], lambda r: r[2])) + " |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--prompt", type=int)
    parser.add_argument("--output", type=int)
    parser.add_argument("--concurrency", type=int)
    parser.add_argument("--rate", type=float)
    parser.add_argument("--evaluate", action="store_true")
    parser.add_argument("--lock-out", type=Path)
    args = parser.parse_args(argv)
    if args.evaluate or args.lock_out:
        engine = Engine()
        rows = simulate_cells(load_cells(), engine)
        if args.evaluate:
            print(evaluate(rows, engine))
        if args.lock_out:
            args.lock_out.write_text(json.dumps(build_lock(rows, engine), indent=2) + "\n", encoding="utf-8", newline="\n")
        return 0
    if not args.prompt or not args.output:
        parser.error("--prompt and --output are needed")
    try:
        result = predict(args.prompt, args.output, concurrency=args.concurrency, rate=args.rate)
    except ValueError as error:
        parser.error(str(error))
    print(f"TTFT p50 {result.p50_s:.2f} s, p95 {result.p95_s:.2f} s (band {result.low_s:.2f} to {result.high_s:.2f})")
    for warning in result.warnings:
        print("warning:", warning)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
