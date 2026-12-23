"""Predict or score F2 v4 on tier F (DGX job J7). Plan and pass marks: docs/evidence/f2_v4_prereg.md.

--plan prints the predictions. With a COMPLETE tier F sweep it scores once. Nothing is fitted here.
"""
import argparse
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import f1_clean_score as f1  # noqa: E402
from scripts.engine_sim_score import STARTUP_KV, F_SHAPES  # noqa: E402
from scripts.gpu_alone import require_alone  # noqa: E402
from b200.f1_clean_sweep import schedule  # noqa: E402
from twinloop import f2_v4 as v4  # noqa: E402

TARGETS = (5.0, 10.0, 20.0, 50.0)
COVERED_MIN, ACCURACY_MIN, BORDERLINE_MAX, PASSES_MIN = 24, 0.95, 0.30, 10


def verdict(rows):
    """rows: (shape, concurrency, load, measured TTFT p95 or None, Range)."""
    if len(rows) != 25:
        raise ValueError("F2 v4 scoring needs 25 cells")
    count = dict.fromkeys(("pass", "wrong_pass", "risky", "wrong_risky", "borderline"), 0)
    for _, _, _, actual, estimate in rows:
        for target in TARGETS:
            answer = v4.judge(estimate, target).lower()
            count[answer] += 1
            if answer != "borderline" and (answer == "pass") != (actual <= target):
                count[f"wrong_{answer}"] += 1
    decided = count["pass"] + count["risky"]
    accuracy = 1 - (count["wrong_pass"] + count["wrong_risky"]) / decided if decided else 0.0
    covered = sum(actual <= estimate.upper for *_, actual, estimate in rows)
    conditions = {"covered": covered >= COVERED_MIN, "no_wrong_pass": count["wrong_pass"] == 0,
                  "accurate_when_decided": accuracy >= ACCURACY_MIN,
                  "useful": count["borderline"] <= BORDERLINE_MAX * len(rows) * len(TARGETS) and count["pass"] >= PASSES_MIN}
    return {"verdict": "PASS" if all(conditions.values()) else "FAIL", "conditions": conditions, "covered": covered,
            "accuracy_when_decided": accuracy, **count,
            "median_upper_over_measured": statistics.median(e.upper / a for *_, a, e in rows),
            "cells": [{"shape": s, "concurrency": c, "load": round(load, 3), "measured_p95_s": a, "lower_s": e.lower,
                       "point_s": e.point, "upper_s": e.upper} for s, c, load, a, e in rows]}


def plan(config):
    for shape in F_SHAPES:
        for cell in sorted((c for c in schedule(STARTUP_KV, "F") if c.shape == shape), key=lambda c: c.ratio):
            yield shape, cell.ratio, cell.concurrency, v4.predict(*shape, cell.concurrency, config, STARTUP_KV)["ttft"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sweep", type=Path, nargs="?")
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    config = v4.load_config()
    if args.plan:
        print("| Prompt | Output | Load | Clients | Lower (s) | Point (s) | Upper (s) | " + " | ".join(f"{t:g} s" for t in TARGETS)
              + " |\n|---:|---:|---:|---:|---:|---:|---:|" + "---|" * len(TARGETS))
        for (prompt, output), load, clients, e in plan(config):
            print(f"| {prompt} | {output} | {load} | {clients} | {e.lower:.2f} | {e.point:.2f} | {e.upper:.2f} | "
                  + " | ".join(v4.judge(e, t) for t in TARGETS) + " |")
        return 0
    if args.sweep is None:
        parser.error("give a sweep directory or --plan")
    require_alone(args.sweep)
    rows = [(p.shape, p.c, p.load, p.ttft, v4.predict(p.prompt, p.output, p.c, config, round(p.cap * (p.prompt + p.output)))["ttft"])
            for p in f1.load_clean(args.sweep, tier="F", expected=25)]
    result = verdict(rows)
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"F2 v4: {result['verdict']}  {result['conditions']}  covered {result['covered']}/25  accuracy when decided "
          f"{result['accuracy_when_decided']:.3f}  wrong PASS {result['wrong_pass']}  borderline {result['borderline']}/100")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
