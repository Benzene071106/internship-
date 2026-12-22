"""Score F1 v2 (twin/f1_sim.py) once on the 20 open cells of J8, the run with random arrivals (tier G, PR 190).

The predictions were written down before the run in docs/evidence/f1_sim_prereg.md. No refitting. The ten sealed cells are
never opened. Run: python scripts/f1_sim_open_score.py <sweepdir> --json-out <sweepdir>/f1_sim_open_score.json
"""
import argparse
import csv
import json
from pathlib import Path
import re
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from twin import f1_sim  # noqa: E402

GATE = 0.30
# Shape -> highest closed-loop requests per second, and the shares of it that are run (tier G in b200/f1_clean_sweep.py).
SHAPES = {(256, 64): 27.25, (256, 512): 12.43, (2048, 64): 5.04, (2048, 512): 3.21}
SEALED = ((1024, 256), (512, 128))
FRACTIONS = (0.2, 0.4, 0.6, 0.8, 0.9)
KEY = re.compile(r"p(\d+)_o(\d+)-rate([\d.]+)-seed61")


def planned():
    return {(shape, round(fraction * most, 2)): fraction for shape, most in SHAPES.items() for fraction in FRACTIONS}


def load(sweep):
    manifest = json.loads((sweep / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    if manifest["status"] != "COMPLETE" or "reason" in manifest or manifest["settings"]["tier"] != "G":
        raise ValueError("not a COMPLETE tier G sweep: nothing is scored")
    rows = {}
    for key, cell in manifest["cells"].items():
        prompt, output, rate = KEY.fullmatch(key).groups()
        shape = int(prompt), int(output)
        if cell["status"] != "complete":
            raise ValueError(f"{key} is not complete: nothing is scored")
        if shape in SEALED:
            continue
        with (sweep / cell["point"]).open(encoding="utf-8", newline="") as file:
            row, = csv.DictReader(file)
        rows[shape, float(rate)] = float(row["ttft_p95_s_client"])
    if set(rows) != set(planned()):
        raise ValueError("the cells differ from the plan: nothing is scored")
    return rows, manifest["kv_cache_tokens"]


def predictions(kv_tokens):
    return {(shape, rate): f1_sim.predict(*shape, rate=rate, kv_tokens=kv_tokens) for shape, rate in planned()}


def score(measured, predicted):
    cells = [{"shape": shape, "rate": rate, "fraction": planned()[shape, rate], "predicted_p95_s": predicted[shape, rate].p95_s,
              "actual_p95_s": actual, "ape": abs(predicted[shape, rate].p95_s / actual - 1)}
             for (shape, rate), actual in sorted(measured.items())]
    error = median(cell["ape"] for cell in cells)
    return {"verdict": "PASS" if error <= GATE else "FAIL", "median_ape": error, "cells": cells,
            "under_predicted": sum(cell["predicted_p95_s"] < cell["actual_p95_s"] for cell in cells)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sweep", type=Path, nargs="?")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--plan", type=int, metavar="KV_TOKENS", help="print the table of predictions and stop")
    args = parser.parse_args(argv)
    if args.plan:
        table = predictions(args.plan)
        for shape, most in SHAPES.items():
            print(f"| {shape} | " + " | ".join(f"{table[shape, round(f * most, 2)].p95_s:.2f}" for f in FRACTIONS) + " |")
        return 0
    if args.sweep is None:
        parser.error("give the sweep directory")
    measured, kv_tokens = load(args.sweep)
    result = score(measured, predictions(kv_tokens))
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"F1 v2 under random arrivals: {result['verdict']}, median TTFT p95 error {result['median_ape']:.4f} (bar {GATE}, n={len(result['cells'])})")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
