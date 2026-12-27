"""Score the open-loop transfer test once (docs/evidence/open_loop_prereg.md).

F1 was fitted with a fixed number of requests in flight. Real users arrive at random. This asks whether F1 still
predicts the first-token latency then. No refitting. The ten sealed cells are not opened here.
"""
import argparse
import csv
from dataclasses import replace
import json
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200.f1_clean_sweep import OPEN_LOOP, schedule  # noqa: E402
from scripts.f1_clean_score import GATE, frozen_model  # noqa: E402
from scripts.gpu_alone import require_alone  # noqa: E402
from twin import f1_nested as nested, f1_validation as audit  # noqa: E402

SEALED = ((1024, 256), (512, 128))


def in_flight(points, rate):
    """Requests in flight at which the closed-loop server reached `rate` requests per second, from the historical sweep."""
    curve = [(0.0, 0.0)]
    for point in sorted(points, key=lambda point: point.c):
        if (served := point.tput / point.output) > curve[-1][1]:
            curve.append((point.c, served))
    for (low, slow), (high, fast) in zip(curve, curve[1:]):
        if rate <= fast:
            return low + (high - low) * (rate - slow) / (fast - slow)
    raise ValueError("rate above the closed-loop maximum")


def predictor():
    """Return predict(shape, rate, capacity) -> (requests in flight, TTFT p95 in seconds)."""
    f1 = frozen_model()
    history = {}
    for point in audit.screen(audit.load_sweep())[0]:
        history.setdefault((point.prompt, point.output), []).append(point)

    def predict(shape, rate, capacity):
        points = history[shape]
        c = in_flight(points, rate)
        return c, nested.finite_prediction(f1(replace(points[0], c=c, cap=capacity)))
    return predict


def load(sweep):
    manifest = json.loads((sweep / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    cells = manifest["cells"]
    planned = {cell.key: cell for cell in schedule(manifest["kv_cache_tokens"], "G")}
    if (manifest["status"] != "COMPLETE" or "reason" in manifest or manifest["settings"]["tier"] != "G"
            or set(cells) != set(planned) or any(cell["status"] != "complete" for cell in cells.values())):
        raise ValueError("Tier G sweep is not COMPLETE: nothing is scored")
    require_alone(sweep)
    rows = []
    for key, cell in planned.items():
        if cell.shape in SEALED:
            continue
        with (sweep / cells[key]["point"]).open(encoding="utf-8", newline="") as file:
            row, = csv.DictReader(file)
        rows.append((cell, float(row["kv_capacity_seqs"]), float(row["ttft_p95_s_client"])))
    return rows


def score(rows, predict):
    cells = []
    for cell, capacity, actual in sorted(rows, key=lambda row: (row[0].shape, row[0].rate)):
        c, predicted = predict(cell.shape, cell.rate, capacity)
        cells.append({"shape": cell.shape, "fraction": cell.ratio, "rate": cell.rate, "closed_loop_c": round(c, 1),
                      "predicted_p95_s": predicted, "actual_p95_s": actual, "ape": audit.ape(actual, predicted),
                      "predicted_over_actual": predicted / actual})
    error = median(cell["ape"] for cell in cells)
    return {"verdict": "PASS" if error <= GATE else "FAIL", "median_ape": error, "cells": cells,
            "under_predicted": sum(cell["predicted_over_actual"] < 1 for cell in cells),
            "median_ratio_by_fraction": {str(fraction): median(cell["predicted_over_actual"] for cell in cells if cell["fraction"] == fraction)
                                         for fraction in sorted({cell["fraction"] for cell in cells})}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sweep", type=Path, nargs="?")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--plan", type=int, metavar="KV_TOKENS", help="print the predictions for a given KV cache and stop")
    args = parser.parse_args(argv)
    predict = predictor()
    if args.plan:
        for shape, most in OPEN_LOOP.items():
            if shape not in SEALED:
                rates = sorted({cell.rate for cell in schedule(args.plan, "G") if cell.shape == shape})
                print(shape, *(f"{rate}/s: c {c:.1f}, {seconds:.2f} s" for rate in rates
                               for c, seconds in [predict(shape, rate, args.plan / sum(shape))]), sep=" | ")
        return 0
    if args.sweep is None:
        parser.error("give the sweep directory")
    result = score(load(args.sweep), predict)
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"F1 under random arrivals: {result['verdict']}, median TTFT p95 error {result['median_ape']:.4f} (bar {GATE}, n={len(result['cells'])})")
    for cell in result["cells"]:
        print(f"  {cell['shape']} {cell['rate']}/s: predicted {cell['predicted_p95_s']:.2f} s, measured {cell['actual_p95_s']:.2f} s")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
