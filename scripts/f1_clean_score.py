"""Score the frozen F1 lock once against a COMPLETE Tier A clean sweep (docs/f1_clean_confirmation_protocol.md).

No refitting, calibration or selection on clean outcomes: the model is trained only on the published historical
sweep, must reproduce the committed lock, and is then applied to the 30 clean cells.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from twin import f1_nested as nested, f1_validation as audit  # noqa: E402

GATE = 0.30
CELLS = 30


def summarize(pairs):
    """pairs: (Point, prediction). Pooled and knee (0.5 <= realized c/KV <= 2.0) median APE, and the verdict."""
    rows = [(p, pred, audit.ape(p.ttft, pred)) for p, pred in pairs]
    knee = [r for r in rows if audit.is_knee(r[0])]
    pooled, knee_median = median(r[2] for r in rows), (median(r[2] for r in knee) if knee else float("nan"))
    ok = knee and pooled <= GATE and knee_median <= GATE
    per_shape = {s: (len([r for r in rows if r[0].shape == s]), median(r[2] for r in rows if r[0].shape == s))
                 for s in sorted({r[0].shape for r in rows})}
    return {"verdict": "PASS" if ok else "FAIL", "pooled_median_ape": pooled, "pooled_n": len(rows),
            "knee_median_ape": knee_median, "knee_n": len(knee), "per_shape": per_shape,
            "cells": [{"shape": p.shape, "c": p.c, "load": round(p.load, 3), "actual_p95_s": p.ttft,
                       "predicted_p95_s": pred, "ape": ape} for p, pred, ape in rows]}


def load_clean(sweep, tier="A", expected=CELLS):
    manifest = json.loads((sweep / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    cells = manifest["cells"]
    if (manifest["status"] != "COMPLETE" or "reason" in manifest or manifest["settings"]["tier"] != tier
            or len(cells) != expected or any(c["status"] != "complete" for c in cells.values())):
        raise ValueError(f"Tier {tier} sweep is not COMPLETE with {expected} complete cells: INCOMPLETE, nothing is scored")
    raw = defaultdict(list)
    for cell in cells.values():
        with (sweep / cell["point"]).open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        if len(rows) != 1:
            raise ValueError(f"{cell['point']}: expected exactly one row")
        raw[f"p{rows[0]['prompt_len']}_o{rows[0]['max_tokens']}"].append(rows[0])
    points, excluded, _ = audit.screen(raw)
    if excluded or len(points) != expected:
        raise ValueError(f"clean rows failed screening ({len(excluded)} excluded): nothing is scored")
    return points


def frozen_model():
    config = nested.load_config()
    train, excluded, _ = audit.screen(audit.load_sweep())
    nested.verify_published_cohort(train, excluded)
    lock = json.loads(nested.LOCK.read_text(encoding="utf-8"))
    if lock != nested.deployment_lock(train, config):
        raise ValueError("historical training data does not reproduce the committed lock")
    return nested.fit_candidate(train, lock["selected"], config)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sweep", type=Path)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    points = load_clean(args.sweep)
    predict = frozen_model()
    result = summarize([(p, nested.finite_prediction(predict(p))) for p in points])
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.json_out:
        args.json_out.write_text(text, encoding="utf-8", newline="\n")
    print(f"F1 clean verdict: {result['verdict']}  pooled median APE {result['pooled_median_ape']:.4f} (n={result['pooled_n']})"
          f"  knee median APE {result['knee_median_ape']:.4f} (n={result['knee_n']})")
    for shape, (n, m) in result["per_shape"].items():
        print(f"  {shape}: n={n} median APE {m:.4f}")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
