"""F1 v3, a CANDIDATE beside the frozen F1 v2 (twin/f1_sim.py). Not blind-tested, not used by the product. docs/evidence/f1_v3_candidate.md

Two changes, both chosen on J8 and J9:

1. The context of generating requests costs less in a step that reads only a short piece of prompt.
2. The band for random arrivals also covers a server that is 5% faster. Near overload, that alone can remove a queue of a minute.

    python -m twin.f1_sim3 --prompt 1024 --output 256 --rate 4
    python -m twin.f1_sim3 --check docs/evidence/f1_j11_cells.csv     # against measured cells
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import dataclass, replace
import json
from pathlib import Path
from statistics import median

from enginesim import Engine, quantile
from scripts.f1_new_shapes_score import verdict
from twin.f1_sim import BAND, SEEDS, closed_ttft, poisson_ttft

FASTER = 0.95


@dataclass(frozen=True)
class Engine3(Engine):
    full_context_tokens: int = 1024  # from this much prompt in a step on, the context costs what v2 assumes for every step
    pace: float = 1.0

    def step_time(self, prompt, generating, context):
        seconds = super().step_time(prompt, generating, context)
        if prompt:
            seconds -= context * self.decode_context_s * (1 - min(1, prompt / self.full_context_tokens))
        return seconds * self.pace


def predict(prompt, output, *, concurrency=None, rate=None, kv_tokens=443_536):
    """(TTFT p95, lower end, upper end) in seconds."""
    engine = Engine3(kv_tokens=kv_tokens)
    if concurrency:
        p95 = quantile(closed_ttft(prompt, output, concurrency, engine), 0.95)
        return p95, p95 * BAND[0], p95 * BAND[1]
    usual, fast = ([quantile(poisson_ttft(prompt, output, rate, e, seed), 0.95) for seed in SEEDS]
                   for e in (engine, replace(engine, pace=FASTER)))
    return median(usual), min(usual + fast) * BAND[0], max(usual + fast) * BAND[1]


def check_cell(row):
    from b200.loadtest import poisson_schedule
    from enginesim import Request, simulate
    shape, random = (int(row["prompt"]), int(row["output"])), row["kind"] == "random"
    level = float(row["level"]) if random else int(float(row["level"]))
    p95, low, high = predict(*shape, **{"rate" if random else "concurrency": level})
    if random:  # As for v2: the point uses the arrival times of the run, the band does not know them.
        arrivals = [Request(offset, *shape) for offset, _ in poisson_schedule(level, 240, int(row["seed"]))]
        p95 = quantile((r.ttft for r in simulate(arrivals, Engine3())), 0.95)
    return {"shape": shape, "kind": row["kind"], "level": level, "actual_p95_s": float(row["actual_p95_s"]),
            "simulated_p95_s": p95, "low_s": low, "high_s": high}


def check(path):
    """The marks of J11's plan, on cells that were scored before. Never a blind verdict."""
    with path.open(encoding="utf-8", newline="") as file, ProcessPoolExecutor() as pool:
        return verdict("J", list(pool.map(check_cell, csv.DictReader(file))))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--prompt", type=int)
    parser.add_argument("--output", type=int)
    parser.add_argument("--rate", type=float)
    parser.add_argument("--concurrency", type=int)
    parser.add_argument("--check", type=Path)
    args = parser.parse_args(argv)
    if args.check:
        result = check(args.check)
        print(json.dumps({name: result[name] for name in ("band", "simulator", "needed", "error_limit", "groups")}, indent=1))
    elif args.prompt and args.output and bool(args.rate) != bool(args.concurrency):
        p95, low, high = predict(args.prompt, args.output, rate=args.rate, concurrency=args.concurrency)
        print(f"CANDIDATE, not blind-tested: TTFT p95 {p95:.2f} s (band {low:.2f} to {high:.2f})")
    else:
        parser.error("give --check, or --prompt, --output and one of --rate and --concurrency")


if __name__ == "__main__":
    main()
