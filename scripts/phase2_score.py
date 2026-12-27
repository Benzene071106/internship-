"""Score the Phase 2 J1 and J2 runs once (docs/evidence/phase2_prereg.md). No refitting, no retuning.

J1a: refusal outside the validated region (tier D cells).  J1b: prefill/decode interference measurement.
J2: stall detector. Every bar is fixed in the preregistration before any cell value is read.
"""
import argparse
import csv
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

OOD_COUNT, CONTROL_COUNT, APE_LIMIT = 8, 2, 0.30
MONOTONE_TOLERANCE, EFFECT_MIN, MIN_LEVELS = 0.05, 1.2, 3
STALLS = 3


def refusal(cells, predict):
    """cells: dicts with shape, c, ratio, kind ('ood'|'control'). Verdict comes from the lock only, never from outcomes."""
    refused = in_region = 0
    rows = []
    for cell in cells:
        pred = predict(tuple(cell["shape"]), cell["c"])
        verdict = "UNKNOWN" if not pred.in_distribution else "IN_REGION"
        refused += cell["kind"] == "ood" and verdict == "UNKNOWN"
        in_region += cell["kind"] == "control" and verdict == "IN_REGION"
        rows.append({**cell, "twin_verdict": verdict})
    ok = refused == OOD_COUNT and in_region == CONTROL_COUNT
    return {"verdict": "PASS" if ok else "FAIL", "ood_refused": refused, "ood_expected": OOD_COUNT,
            "controls_in_region": in_region, "controls_expected": CONTROL_COUNT, "cells": rows}


def justification(rows, f1_predict):
    """Informational only: would the frozen F1 point prediction have been wrong where the twin refused?"""
    out = []
    for r in rows:
        if r.get("actual_p95_s") is None:
            out.append({**r, "ape": None, "refusal_justified": None})
            continue
        try:
            pred = f1_predict(r)
        except (ValueError, ArithmeticError, KeyError):
            pred = None
        ape = None if pred is None else abs(pred - r["actual_p95_s"]) / r["actual_p95_s"]
        out.append({**r, "predicted_p95_s": pred, "ape": ape,
                    "refusal_justified": None if ape is None else ape > APE_LIMIT})
    return out


def interference(levels):
    """levels: dicts with aggressor_concurrency and victim {ttft_p95_s_client, itl_p95_s_client, valid}."""
    pts = []
    for row in sorted(levels, key=lambda r: r["aggressor_concurrency"]):
        v = row.get("victim") or {}
        try:
            if str(v.get("valid")) != "True":
                continue
            pts.append((row["aggressor_concurrency"], float(v["ttft_p95_s_client"]), float(v["itl_p95_s_client"])))
        except (TypeError, ValueError, KeyError):
            continue
    if len(pts) < MIN_LEVELS or pts[0][0] != 0:
        return {"verdict": "INCONCLUSIVE", "reason": "fewer than 3 valid levels or no aggressor-free baseline", "points": pts}
    mono = all(b >= a * (1 - MONOTONE_TOLERANCE) for (_, _, a), (_, _, b) in zip(pts, pts[1:])) \
        and all(b >= a * (1 - MONOTONE_TOLERANCE) for (_, a, _), (_, b, _) in zip(pts, pts[1:]))
    effect = pts[-1][2] / pts[0][2]
    verdict = "SUPPORTED" if mono and effect >= EFFECT_MIN else "NOT_SUPPORTED"
    return {"verdict": verdict, "monotone": mono, "itl_p95_ratio_top_over_zero": effect, "points": pts}


def stall(result):
    stalls = result.get("stalls", [])
    caught = sum(bool(s["flagged"]) for s in stalls)
    control = result.get("control", {}).get("flagged")
    ok = len(stalls) == STALLS and caught == STALLS and control is False
    return {"verdict": "PASS" if ok else "FAIL", "stalls_flagged": caught, "stalls": len(stalls), "control_flagged": control}


def load_tier_d(sweep):
    manifest = json.loads((sweep / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    if manifest["settings"]["tier"] != "D":
        raise ValueError("not a tier D sweep")
    from b200 import f1_clean_sweep as job
    ood = {tuple(s) for s in job.OOD_SHAPES} | {s for s, _ in job.OOD_LOADS}
    cells = []
    for key, cell in sorted(manifest["cells"].items()):
        shape = tuple(cell["shape"])
        kind = "control" if (shape, cell["ratio"]) in {(s, float(r)) for s, r in job.CONTROLS} else "ood"
        row = {"key": key, "shape": list(shape), "c": cell["concurrency"], "ratio": cell["ratio"], "kind": kind,
               "status": cell["status"], "actual_p95_s": None, "cap": cell["capacity"]}
        if cell["status"] == "complete":
            with (sweep / cell["point"]).open(encoding="utf-8-sig", newline="") as handle:
                row["actual_p95_s"] = float(next(csv.DictReader(handle))["ttft_p95_s_client"])
        cells.append(row)
    return cells, ood


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sweep", type=Path)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    from scripts import f1_clean_score as f1
    from twin import f1_nested as nested
    from twin.f1_validation import Point
    from twinloop import f2_preflight
    lock = json.loads(nested.LOCK.read_text(encoding="utf-8"))
    cells, _ = load_tier_d(args.sweep)
    refused = refusal(cells, f2_preflight.load_predictor(lock))
    model = f1.frozen_model()

    def f1_predict(r):
        prompt, output = r["shape"]
        return nested.finite_prediction(model(Point(f"p{prompt}_o{output}", r["c"], prompt, output, r["cap"],
                                                    r["actual_p95_s"], 1.0)))
    refused["justification"] = justification(refused["cells"], f1_predict)
    out = {"j1a_refusal": refused}
    inter = args.sweep / "interference" / "interference.json"
    if inter.is_file():
        out["j1b_interference"] = interference(json.loads(inter.read_text())["levels"])
    probe = args.sweep / "stall" / "stall.json"
    if probe.is_file():
        out["j2_stall"] = stall(json.loads(probe.read_text()))
    text = json.dumps(out, indent=2, sort_keys=True, allow_nan=False, default=str) + "\n"
    if args.json_out:
        args.json_out.write_text(text, encoding="utf-8", newline="\n")
    print(f"J1a refusal: {refused['verdict']}  OOD refused {refused['ood_refused']}/{OOD_COUNT}  "
          f"controls in region {refused['controls_in_region']}/{CONTROL_COUNT}")
    if "j1b_interference" in out:
        print(f"J1b interference: {out['j1b_interference']['verdict']}")
    if "j2_stall" in out:
        print(f"J2 stall: {out['j2_stall']['verdict']}  flagged {out['j2_stall']['stalls_flagged']}/{STALLS}  control flagged {out['j2_stall']['control_flagged']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
