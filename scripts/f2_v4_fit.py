"""Calibrate the F2 v4 margins on cells already measured, and check them on shapes left out.

Run: python scripts/f2_v4_fit.py          prints the checks, exit 1 if configs/f2_v4.json does not match
     python scripts/f2_v4_fit.py --write  also writes configs/f2_v4.json with status CANDIDATE

Margin = the largest measured / simulated ratio seen, so every cell used is inside its range. No GPU is involved and
these cells were seen while the simulator was built: this is not a blind test.
"""
import argparse
import csv
from dataclasses import asdict
import json
import math
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from enginesim import Engine  # noqa: E402
from scripts import f2_v3_fit  # noqa: E402
from twin import f1_validation as audit  # noqa: E402
from twinloop import f2_v4 as v4  # noqa: E402

GRID = tuple(round(3 * 20 ** (i / 19), 2) for i in range(20))  # TTFT targets from 3 to 60 s
OLD_KV = 477_504  # KV cache of the 8 December sweep


def clean_cells():
    """65 cells on an exclusive GPU: (shape, load, {metric: measured}, {metric: raw range})."""
    concurrency = {(r["shape"], min(f2_v3_fit.v3.LOADS, key=lambda x: abs(x - float(r["load"])))): int(r["c"])
                   for r in csv.DictReader(f2_v3_fit.DATA.open(encoding="utf-8"))}
    return [(c["shape"], c["load"], {"ttft": c["actual"]},
             v4.raw(c["p"], c["o"], concurrency[c["shape"], c["load"]], Engine())) for c in f2_v3_fit.load_cells()]


def old_cells():
    """The 8 December sweep on a shared GPU. The only source for light loads and for inter-token latency."""
    points = {(p.shape, p.c): p for p in audit.screen(audit.load_sweep())[0]}
    cells = []
    for shape, rows in audit.load_sweep().items():
        for row in rows:
            if p := points.get((shape, int(float(row["concurrency"])))):
                cells.append((shape, p.load, {"ttft": p.ttft, "itl": float(row["itl_p95_s_client"])},
                              v4.raw(p.prompt, p.output, p.c, Engine(kv_tokens=OLD_KV))))
    return cells


def margins(cells, metric):
    used = [(c[2][metric], c[3][metric]) for c in cells if metric in c[2]]
    low = min(1.0, *(actual / r.lower for actual, r in used))
    high = max(1.0, *(actual / r.upper for actual, r in used))
    return [math.floor(low * 1000) / 1000, math.ceil(high * 1000) / 1000]


def left_out(cells, metric, targets):
    """Each shape judged with margins from the other shapes only."""
    count = dict.fromkeys(("right", "wrong_pass", "wrong_risky", "borderline"), 0)
    covered, alarms, sharp = 0, 0, []  # alarms: met the target but was not passed, as v1 to v3 count it
    for shape, _, measured, r in cells:
        low, high = margins([c for c in cells if c[0] != shape], metric)
        r, actual = r[metric], measured[metric]
        estimate = v4.Range(r.lower * low, r.point, r.upper * high)
        covered += actual <= estimate.upper
        sharp.append(estimate.upper / actual)
        for target in targets:
            verdict = v4.judge(estimate, target)
            alarms += verdict != "PASS" and actual <= target
            if verdict == "BORDERLINE":
                count["borderline"] += 1
            else:
                count["right" if (verdict == "PASS") == (actual <= target) else f"wrong_{verdict.lower()}"] += 1
    total = sum(count.values())
    decided = total - count["borderline"]
    return {"cells": len(cells), "covered": covered, "median_upper_over_measured": round(statistics.median(sharp), 3),
            **count, "two_way_accuracy": round((total - alarms - count["wrong_pass"]) / total, 4), "accuracy_when_decided": round(count["right"] / decided, 4), "borderline_share": round(count["borderline"] / total, 4)}


def v3_left_out():
    """The frozen v3 rule on the same cells and targets, refitted without each shape: PASS or RISKY only."""
    cells, v3, right, total, frozen = f2_v3_fit.load_cells(), f2_v3_fit.v3, 0, 0, f2_v3_fit.v3.COEF
    try:
        for shape in {c["shape"] for c in cells}:
            v3.COEF = f2_v3_fit.fit([c for c in cells if c["shape"] != shape])
            for c in (c for c in cells if c["shape"] == shape):
                upper = c["pred"] * v3.factor_at(c["load"], c["p"], c["o"])
                right += sum((c["load"] <= 1 and upper <= t) == (c["actual"] <= t) for t in GRID)
                total += len(GRID)
    finally:
        v3.COEF = frozen
    return round(right / total, 4)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    clean, old = clean_cells(), old_cells()
    light = [c for c in old if c[1] < 0.49]
    itl = margins(old, "itl")
    fitted = {"measured": {"ttft": margins(clean, "ttft"), "itl": itl}, "light": {"ttft": margins(light, "ttft"), "itl": itl}}
    print("margins", json.dumps(fitted))
    for name, cells, metric, targets in (("clean TTFT", clean, "ttft", GRID), ("light TTFT", light, "ttft", (1, 2, 3, 5, 7.5, 10)),
                                         ("old ITL", old, "itl", (0.05, 0.1, 0.2, 0.4))):
        print(f"left-one-shape-out, {name}:", json.dumps(left_out(cells, metric, targets)))
    print("two-way accuracy of F2 v3 on the clean TTFT cells:", v3_left_out())
    if args.write:
        v4.CONFIG.write_text(json.dumps({"status": "CANDIDATE", "margins": fitted, "engine": asdict(Engine())}, indent=2) + "\n",
                             encoding="utf-8", newline="\n")
    return 0 if v4.load_config()["margins"] == fitted else 1


if __name__ == "__main__":
    raise SystemExit(main())
