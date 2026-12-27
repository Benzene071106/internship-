"""F1 v2: first-token latency from the engine simulator, for a fixed number in flight or for random arrivals.

F1 v1 (`f1_nested`, frozen in configs/f1_deployment_lock.json) draws a curve through one closed-loop sweep. It has no idea
of an arrival, so it cannot answer "what happens at 10 requests per second?". F1 v2 runs `enginesim` instead.

The p95 is the simulated one, uncorrected: a correction for shape and load made it worse on shapes it had not seen.

* Fixed number in flight: the band around p95 holds the middle 90% of measured / simulated on 65 B200 cells.
* Random (Poisson) arrivals: the median over 16 arrival sequences. The band runs from the luckiest to the unluckiest one,
  widened by the same measured spread. Near capacity the sequence alone can decide between 1 and 70 seconds.

    python -m twin.f1_sim --prompt 1024 --output 256 --concurrency 200
    python -m twin.f1_sim --prompt 1024 --output 256 --rate 4
    python -m twin.f1_sim --prompt 1024 --output 256 --slo 3        # how many requests per second fit?
    python -m twin.f1_sim --evaluate            # compare with the 65 measured cells
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import dataclass, replace
from functools import partial
import math
from pathlib import Path
import random
import re
from statistics import mean, median

from enginesim import Engine, Request, closed_loop, measured_window, quantile, simulate

ROOT = Path(__file__).resolve().parents[1]
CELLS = ROOT / "docs/evidence/f2_v3_dev_cells.csv"
BAND = (0.92, 1.45)  # measured / simulated p95, 5th and 95th percentile of the 65 cells; docs/evidence/f1_sim_prereg.md
DURATION_S = 240.0  # what b200/loadtest.py measures per cell
UNSTABLE = 5         # unluckiest over luckiest arrival sequence
SEEDS = tuple(range(1, 17))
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


def load_of(prompt, output, concurrency, engine):
    return concurrency * (prompt + output) / engine.kv_tokens


def _simulated_p95(cell, engine):
    return quantile(closed_ttft(*cell.shape, cell.concurrency, engine), 0.95)


def simulate_cells(cells, engine):
    with ProcessPoolExecutor() as pool:
        return list(zip(cells, pool.map(partial(_simulated_p95, engine=engine), cells)))


def predict(prompt, output, *, concurrency=None, rate=None, kv_tokens=None, max_num_seqs=None):
    """TTFT for one workload. Give either `concurrency` (requests always in flight) or `rate` (requests per second)."""
    if (concurrency is None) == (rate is None):
        raise ValueError("give either concurrency or rate")
    if min(prompt, output) < 1 or not (concurrency or rate) or (concurrency or rate) < 0 or not math.isfinite(concurrency or rate):
        raise ValueError("prompt, output and load must be positive")
    engine = Engine()
    engine = replace(engine, kv_tokens=kv_tokens or engine.kv_tokens, max_num_seqs=max_num_seqs or engine.max_num_seqs)
    warnings = [f"{name} is outside the measured range {low} to {high}"
                for name, value in (("prompt", prompt), ("output", output))
                for low, high in [FITTED[name]] if not low <= value <= high]
    if concurrency is not None:
        load = load_of(prompt, output, concurrency, engine)
        low, high = FITTED["load"]
        if not low <= load <= high:
            warnings.append(f"load {load:.2f} is outside the measured range {low} to {high}")
        ttft = closed_ttft(prompt, output, concurrency, engine)
        p95 = quantile(ttft, 0.95)
        return Prediction(quantile(ttft, 0.5), p95, p95 * BAND[0], p95 * BAND[1], load, tuple(warnings))

    warnings.append("random arrivals: not yet checked against a clean B200 run")
    runs = [poisson_ttft(prompt, output, rate, engine, seed) for seed in SEEDS]
    p95 = [quantile(run, 0.95) for run in runs]
    halves = [(median(run[:len(run) // 2 or 1]), median(run[len(run) // 2:])) for run in runs]
    if median(second for _, second in halves) > 1 + 2 * median(first for first, _ in halves):
        warnings.append(f"overload: the queue keeps growing, so the value holds only for a run of {DURATION_S:.0f} s")
    elif max(p95) > UNSTABLE * min(p95):
        warnings.append("on the edge of overload: the order of arrivals alone decides between fast and very slow")
    return Prediction(median(quantile(run, 0.5) for run in runs), median(p95), min(p95) * BAND[0], max(p95) * BAND[1], math.nan, tuple(warnings))


def capacity(prompt, output, slo_s, *, kv_tokens=None):
    """Highest rate of random arrivals, within 2%, whose whole p95 band stays at or below `slo_s`. 0.0 if none does."""
    if not (math.isfinite(slo_s) and slo_s > 0):
        raise ValueError("the latency target must be positive")

    def fits(rate):
        # A rising queue at the end of the run would go on rising, whatever the p95 of the run says.
        result = predict(prompt, output, rate=rate, kv_tokens=kv_tokens)
        return result.high_s <= slo_s and not any("overload:" in warning for warning in result.warnings)

    low, high = 0.0, 0.1  # At a lower rate a run has too few requests for a p95.
    while fits(high):
        low, high = high, high * 2
    while low and high / low > 1.02:
        middle = math.sqrt(low * high)
        low, high = (middle, high) if fits(middle) else (low, middle)
    return low


def evaluate(rows, engine):
    def row(name, pairs):
        errors = [abs(predicted / actual - 1) for actual, predicted in pairs]
        return f"| {name} | {median(errors):.1%} | {mean(errors):.1%} | {sum(e <= 0.3 for e in errors)} of {len(errors)} |"

    lines = ["| Model | Median error | Mean error | Cells within 30% |", "|---|---:|---:|---:|",
             row("F1 v1", [(cell.actual, cell.v1) for cell, _ in rows]),
             row("F1 v2", [(cell.actual, simulated) for cell, simulated in rows]),
             "", "| Load | F1 v1 | F1 v2 |", "|---|---:|---:|"]
    for level in (0.5, 0.75, 1.0, 1.5, 2.0):
        part = [(c, s) for c, s in rows if abs(load_of(*c.shape, c.concurrency, engine) - level) < 0.05]
        lines.append(f"| {level} | {median(abs(c.v1 / c.actual - 1) for c, _ in part):.1%} | "
                     f"{median(abs(s / c.actual - 1) for c, s in part):.1%} |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--prompt", type=int)
    parser.add_argument("--output", type=int)
    parser.add_argument("--concurrency", type=int)
    parser.add_argument("--rate", type=float)
    parser.add_argument("--slo", type=float, metavar="SECONDS", help="TTFT p95 target: print the highest rate that meets it")
    parser.add_argument("--evaluate", action="store_true")
    args = parser.parse_args(argv)
    if args.evaluate:
        print(evaluate(simulate_cells(load_cells(), Engine()), Engine()))
        return 0
    if not args.prompt or not args.output:
        parser.error("--prompt and --output are needed")
    try:
        if args.slo is not None:
            rate = capacity(args.prompt, args.output, args.slo)
            print(f"up to {rate:.2f} requests/s keep TTFT p95 at or below {args.slo:g} s (modeled)" if rate
                  else f"no rate of 0.1 requests/s or more keeps TTFT p95 at or below {args.slo:g} s (modeled)")
            return 0
        result = predict(args.prompt, args.output, concurrency=args.concurrency, rate=args.rate)
    except ValueError as error:
        parser.error(str(error))
    print(f"TTFT p50 {result.p50_s:.2f} s, p95 {result.p95_s:.2f} s (band {result.low_s:.2f} to {result.high_s:.2f})")
    for warning in result.warnings:
        print("warning:", warning)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
