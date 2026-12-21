"""Score the one-run tests once: F1 second confirmation (tier C) and the F2 calibrated bound (docs/evidence/one_run_prereg.md).

F3 is scored by scripts/f3_interference_check.py on f3_coalitions/coalitions.json. No refitting or retuning here.
"""
import argparse
import json
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import f1_clean_score as f1  # noqa: E402
from twin import f1_nested as nested, f1_validation as audit  # noqa: E402

CELLS = 25
KNOTS = ((0.5, 1.000), (0.75, 1.048), (1.0, 1.261), (1.5, 1.302), (2.0, 1.020))  # frozen on the 30 first-confirmation cells
LOAD_TOLERANCE = 0.01  # realized c/KV sits slightly off the nominal ratio
TARGETS = (3.0, 5.0)
COVERAGE_MIN, FALSE_ALARM_MAX, SHARP_MAX, MIN_NON_BREACH = 23, 0.5, 1.6, 5


def factor(load, knots=KNOTS):
    lo, hi = knots[0][0] - LOAD_TOLERANCE, knots[-1][0] + LOAD_TOLERANCE
    if not lo <= load <= hi:
        return None
    load = min(max(load, knots[0][0]), knots[-1][0])
    for (x0, y0), (x1, y1) in zip(knots, knots[1:]):
        if x0 <= load <= x1:
            return y0 + (y1 - y0) * (load - x0) / (x1 - x0)


def f2_verdict(pairs, old_factor=None, knots=KNOTS, targets=TARGETS, knots_for=None):
    """pairs: (Point, F1 point prediction). Conditions 1 to 4 of the preregistration. knots_for(point) gives per-shape knots."""
    if len(pairs) != CELLS:
        raise ValueError(f"F2 scoring needs {CELLS} cells")
    rows = []
    for p, pred in pairs:
        u = factor(p.load, knots_for(p) if knots_for else knots)
        rows.append({"shape": p.shape, "c": p.c, "load": round(p.load, 3), "actual_p95_s": p.ttft,
                     "predicted_p95_s": pred, "upper_s": None if u is None else pred * u,
                     "old_upper_s": None if old_factor is None else pred * max(1.0, old_factor)})
    covered = sum(r["upper_s"] is not None and r["actual_p95_s"] <= r["upper_s"] for r in rows)
    judged = passes = missed = false_alarms = non_breach = 0
    for r in rows:
        if r["load"] > 1 + LOAD_TOLERANCE:
            continue
        for target in targets:
            judged += 1
            breach = r["actual_p95_s"] > target
            verdict = "PASS" if r["upper_s"] is not None and r["upper_s"] <= target else "RISKY"
            passes += verdict == "PASS"
            missed += verdict == "PASS" and breach
            non_breach += not breach
            false_alarms += verdict == "RISKY" and not breach
    ratios = [r["upper_s"] / r["actual_p95_s"] for r in rows if r["upper_s"] is not None]
    sharp = median(ratios) if ratios else float("inf")
    useful = None if non_breach < MIN_NON_BREACH else (false_alarms / non_breach <= FALSE_ALARM_MAX and passes >= 1)
    conditions = {"coverage": covered >= COVERAGE_MIN, "no_missed_breaches": missed == 0, "useful": useful,
                  "sharp": sharp <= SHARP_MAX}
    if not conditions["coverage"] or not conditions["no_missed_breaches"] or not conditions["sharp"] or useful is False:
        verdict = "FAIL"
    else:
        verdict = "INCONCLUSIVE" if useful is None else "PASS"
    return {"verdict": verdict, "conditions": conditions, "covered": covered, "cells": len(rows), "judged": judged,
            "passes": passes, "missed_breaches": missed, "false_alarms": false_alarms, "non_breach_judgements": non_breach,
            "median_upper_over_actual": sharp, "cells_detail": rows}


def old_upper_factor():
    config = nested.load_config()
    train, _, _ = audit.screen(audit.load_sweep())
    lock = json.loads(nested.LOCK.read_text(encoding="utf-8"))
    return nested.score_inner(train, lock["selected"], config).band[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sweep", type=Path)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    points = f1.load_clean(args.sweep, tier="C", expected=CELLS)
    predict = f1.frozen_model()
    pairs = [(p, nested.finite_prediction(predict(p))) for p in points]
    first = f1.summarize(pairs)
    second = f2_verdict(pairs, old_upper_factor())
    out = {"f1_second_confirmation": first, "f2_calibrated_bound": second}
    text = json.dumps(out, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if args.json_out:
        args.json_out.write_text(text, encoding="utf-8", newline="\n")
    print(f"F1 second confirmation: {first['verdict']}  pooled median APE {first['pooled_median_ape']:.4f}"
          f" (n={first['pooled_n']})  knee {first['knee_median_ape']:.4f} (n={first['knee_n']})")
    print(f"F2 calibrated bound: {second['verdict']}  conditions {second['conditions']}  covered {second['covered']}/"
          f"{second['cells']}  passes {second['passes']}  missed {second['missed_breaches']}  "
          f"false alarms {second['false_alarms']}/{second['non_breach_judgements']}  "
          f"median upper/actual {second['median_upper_over_actual']:.3f}")
    return 0 if first["verdict"] == "PASS" and second["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
