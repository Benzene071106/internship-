"""Calibrate and test F2 v4 at light load from one tier H sweep. Plan: docs/evidence/f2_light_prereg.md.

--plan prints the simulated values. With a COMPLETE sweep, three shapes set the light-load margins and the other three
test them against the targets of configs/slos.yaml. Run it once.
"""
import argparse
import csv
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200.f1_clean_sweep import H_SHAPES, schedule  # noqa: E402
from enginesim import Engine  # noqa: E402
from scripts.engine_sim_score import STARTUP_KV  # noqa: E402
from scripts.f2_v4_fit import margins  # noqa: E402
from twinloop import f2_v4 as v4  # noqa: E402

CALIBRATE, TEST = H_SHAPES[:3], H_SHAPES[3:]
TARGETS = {"ttft": (3.0, 5.0), "itl": (0.05, 0.1)}
COVERED_MIN, ACCURACY_MIN, DECIDED_MIN = 28, 0.95, 0.5  # of 30 values, of decided answers, of 60 judgements


def load(sweep):
    """[(shape, concurrency, {metric: measured}, {metric: raw range})]"""
    manifest = json.loads((sweep / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    planned = {(c.shape, c.concurrency) for c in schedule(manifest["kv_cache_tokens"], "H")}
    if (manifest["status"] != "COMPLETE" or "reason" in manifest or manifest["settings"]["tier"] != "H"
            or any(c["status"] != "complete" for c in manifest["cells"].values())
            or {(tuple(c["shape"]), c["concurrency"]) for c in manifest["cells"].values()} != planned):
        raise ValueError("needs a COMPLETE tier H sweep: nothing is scored")
    engine, cells = Engine(kv_tokens=manifest["kv_cache_tokens"]), []
    for cell in manifest["cells"].values():
        with (sweep / cell["point"]).open(encoding="utf-8-sig", newline="") as file:
            row, = csv.DictReader(file)
        shape, level = tuple(cell["shape"]), cell["concurrency"]
        if row["valid"] != "True" or (int(row["prompt_len"]), int(row["max_tokens"]), int(row["concurrency"])) != (*shape, level):
            raise ValueError(f"{cell['point']}: invalid or not the planned cell")
        measured = {"ttft": float(row["ttft_p95_s_client"]), "itl": float(row["itl_p95_s_client"])}
        if not all(0 < v < float("inf") for v in measured.values()):
            raise ValueError(f"{cell['point']}: missing measurement")
        cells.append((shape, level, measured, v4.raw(*shape, level, engine)))
    return cells


def verdict(cells):
    fitted = {m: margins([c for c in cells if c[0] in CALIBRATE], m) for m in TARGETS}
    rows = []
    for shape, level, measured, simulated in cells:
        if shape not in TEST:
            continue
        for metric, targets in TARGETS.items():
            r, (low, high) = simulated[metric], fitted[metric]
            estimate = v4.Range(r.lower * low, r.point, r.upper * high)
            rows.append({"shape": shape, "concurrency": level, "metric": metric, "measured_s": measured[metric],
                         "lower_s": estimate.lower, "point_s": estimate.point, "upper_s": estimate.upper,
                         "answers": {str(t): v4.judge(estimate, t) for t in targets}})
    if len(rows) != 30:
        raise ValueError("light-load scoring needs 15 test cells")
    answers = [(answer, r["measured_s"] <= float(t)) for r in rows for t, answer in r["answers"].items()]
    decided = [(answer == "PASS") == met for answer, met in answers if answer != "BORDERLINE"]
    covered = sum(r["measured_s"] <= r["upper_s"] for r in rows)
    wrong_pass = sum(answer == "PASS" and not met for answer, met in answers)
    accuracy = sum(decided) / len(decided) if decided else 0.0
    conditions = {"covered": covered >= COVERED_MIN, "no_wrong_pass": wrong_pass == 0, "accurate_when_decided": accuracy >= ACCURACY_MIN,
                  "useful": len(decided) >= DECIDED_MIN * len(answers) and any(a == "PASS" for a, _ in answers)}
    return {"verdict": "PASS" if all(conditions.values()) else "FAIL", "conditions": conditions, "margins": fitted, "covered": covered,
            "judgements": len(answers), "decided": len(decided), "accuracy_when_decided": accuracy, "wrong_pass": wrong_pass,
            "median_error": {m: statistics.median(abs(r["point_s"] / r["measured_s"] - 1) for r in rows if r["metric"] == m) for m in TARGETS},
            "cells": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sweep", type=Path, nargs="?")
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    if args.plan:
        print("| Prompt | Output | Load | Clients | Role | TTFT p95 (s) | ITL p95 (ms) |\n|---:|---:|---:|---:|---|---:|---:|")
        for cell in sorted(schedule(STARTUP_KV, "H"), key=lambda c: (H_SHAPES.index(c.shape), c.ratio)):
            r = v4.raw(*cell.shape, cell.concurrency, Engine(kv_tokens=STARTUP_KV))
            print(f"| {cell.shape[0]} | {cell.shape[1]} | {cell.ratio} | {cell.concurrency} | "
                  f"{'sets margins' if cell.shape in CALIBRATE else 'test'} | {r['ttft'].point:.2f} | {r['itl'].point * 1000:.0f} |")
        return 0
    if args.sweep is None:
        parser.error("give a sweep directory or --plan")
    result = verdict(load(args.sweep))
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"F2 v4 light load: {result['verdict']}  {result['conditions']}  covered {result['covered']}/30  decided "
          f"{result['decided']}/60  accuracy when decided {result['accuracy_when_decided']:.3f}  margins {result['margins']}")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
