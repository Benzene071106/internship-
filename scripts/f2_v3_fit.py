"""Reproduce the F2 v3 fit and its out-of-sample checks from the 80 measured rows (docs/evidence/f2_v3_dev_cells.csv).

Run: python scripts/f2_v3_fit.py [--check]. Replicate pairs (tier A) are averaged: 65 independent cells, 13 shapes.
Each coefficient pair is the log upper envelope of actual/predicted at one nominal load (a linear program: smallest
bound that lies on or above every cell).
"""
import csv
import math
from pathlib import Path
import re
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import f2_v3_score as v3  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "docs" / "evidence" / "f2_v3_dev_cells.csv"


def load_cells(path=DATA):
    groups = {}
    for row in csv.DictReader(path.open(encoding="utf-8")):
        prompt, output = map(int, re.fullmatch(r"p(\d+)_o(\d+)", row["shape"]).groups())
        load = min(v3.LOADS, key=lambda x: abs(x - float(row["load"])))
        groups.setdefault((row["shape"], load), []).append((row, prompt, output))
    return [{"shape": s, "tier": g[0][0]["tier"], "p": g[0][1], "o": g[0][2], "load": load,
             "actual": statistics.mean(float(r["actual_p95_s"]) for r, _, _ in g), "pred": float(g[0][0]["pred_p95_s"])}
            for (s, load), g in groups.items()]


def fit(cells, feature=v3.FEATURE):
    from scipy.optimize import linprog
    coef = {}
    for load in v3.LOADS:
        sub = [c for c in cells if c["load"] == load]
        x = [[1.0] + ([v3.feature(feature[load], c["p"], c["o"])] if feature[load] else []) for c in sub]
        y = [math.log(c["actual"] / c["pred"]) for c in sub]
        cost = [sum(col) for col in zip(*x)]
        result = linprog(cost, A_ub=[[-v for v in row] for row in x], b_ub=[-v for v in y],
                         bounds=[(None, None)] * len(cost), method="highs")
        coef[load] = tuple(float(v) for v in result.x)
    return coef


def covered(coef, cells, feature=v3.FEATURE):
    old = v3.COEF, v3.FEATURE
    v3.COEF, v3.FEATURE = coef, feature
    try:
        return [c["actual"] <= c["pred"] * v3.factor_at(c["load"], c["p"], c["o"]) for c in cells]
    finally:
        v3.COEF, v3.FEATURE = old


def main(argv=None):
    cells = load_cells()
    coef = fit(cells)
    print("independent cells", len(cells), "shapes", len({c["shape"] for c in cells}))
    for load in v3.LOADS:
        print(load, [round(v, 4) for v in coef[load]], "frozen", v3.COEF[load])
    hits = []
    for shape in sorted({c["shape"] for c in cells}):
        hits += covered(fit([c for c in cells if c["shape"] != shape]), [c for c in cells if c["shape"] == shape])
    print(f"leave-one-shape-out coverage {sum(hits)}/{len(hits)}")
    for tier in "ACE":
        h = covered(fit([c for c in cells if c["tier"] != tier]), [c for c in cells if c["tier"] == tier])
        print(f"leave-tier-{tier}-out coverage {sum(h)}/{len(h)}")
    return 0 if all(abs(a - b) < 5e-4 for load in v3.LOADS for a, b in zip(coef[load], v3.COEF[load])) else 1


if __name__ == "__main__":
    raise SystemExit(main())
