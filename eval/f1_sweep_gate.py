"""Audit F1 leave-one-shape-out quality on the pinned historical closed-loop sweep."""
import argparse
import csv
import io
import json
import math
from pathlib import Path
from statistics import mean, median
import subprocess


ROOT = Path(__file__).resolve().parents[1]
SWEEP_COMMIT = "13158109e3cef666a2817c5668676605a99ae36c"
SHAPES = ("p256_o64", "p256_o512", "p2048_o64", "p2048_o512")
SUSPECT_POINTS = {("p2048_o64", 256), ("p2048_o64", 384)}
APE_LIMIT = 0.30
METRICS = {
    "throughput": ("out_tok_per_s_server", "pred_out_tok_per_s"),
    "client_ttft": ("ttft_p95_s_client", "pred_ttft_p95_s"),
}


def number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def screen_historical_sweep(shape_rows):
    """Keep the raw input intact and return eligible steady-state rows and their exclusions."""
    eligible, excluded = {}, []
    for shape, rows in shape_rows.items():
        eligible[shape] = []
        for row in rows:
            concurrency = number(row.get("concurrency"))
            cap = number(row.get("kv_capacity_seqs"))
            reason = (row.get("invalid_reason") or "").strip()
            if (shape, concurrency) in SUSPECT_POINTS:
                reason = "suspect shared GPU point; require clean repeat"
            elif reason.lower() not in ("", "nan") or str(row.get("valid")).lower() != "true":
                reason = "invalid measurement"
            elif concurrency is None or concurrency <= 0 or cap is None or cap <= 0:
                reason = "missing or invalid concurrency/KV capacity"
            elif concurrency > cap or str(row.get("beyond_kv_capacity")).lower() == "true":
                reason = "beyond KV capacity"
            else:
                eligible[shape].append(row)
                continue
            excluded.append({"shape": shape, "concurrency": concurrency, "reason": reason})
    return eligible, excluded


def scored_metric(pairs):
    observed, predicted = zip(*pairs) if pairs else ((), ())
    errors = [abs(a - b) for a, b in pairs if a is not None and b is not None and a > 0 and b >= 0]
    ape = [abs(a - b) / a for a, b in pairs if a is not None and b is not None and a > 0 and b >= 0]
    missing = len(observed) - len(ape)
    nonphysical = sum(value is not None and value < 0 for value in predicted)
    typical = median(ape) if ape else None
    if nonphysical or (typical is not None and typical > APE_LIMIT):
        status = "FAIL"
    elif missing or not ape:
        status = "INCONCLUSIVE"
    else:
        status = "PASS"
    return {"samples": len(ape), "missing_or_invalid": missing, "nonphysical_predictions": nonphysical,
            "mae": mean(errors) if errors else None, "median_ape": typical, "status": status}


def audit(shape_rows, *, fit_shape, predict, fit_cross=None, predict_cross=None):
    eligible, excluded = screen_historical_sweep(shape_rows)
    fits = {shape: fit_shape(rows, shape) for shape, rows in eligible.items() if rows}
    folds = {}
    all_pairs = {metric: [] for metric in METRICS}
    for hold, rows in eligible.items():
        training = sorted(shape for shape in fits if shape != hold)
        if fit_cross is not None:
            cross = fit_cross({shape: eligible[shape] for shape in training})
            outputs = [predict_cross(cross, rows)]
        else:
            outputs = [predict(fits[shape], rows) for shape in training]
        metrics = {}
        for name, (actual_key, predicted_key) in METRICS.items():
            pairs = []
            for index, row in enumerate(rows):
                actual = number(row.get(actual_key))
                guesses = [number(output[index].get(predicted_key)) for output in outputs]
                # Preserve F1's mean-of-training-shapes LOSO behavior.
                prediction = mean(guesses) if guesses and None not in guesses else None
                pairs.append((actual, prediction))
            metrics[name] = scored_metric(pairs)
            all_pairs[name].extend(pairs)
        folds[hold] = {"training_shapes": training, "eligible_rows": len(rows), "metrics": metrics}
    overall = {name: scored_metric(pairs) for name, pairs in all_pairs.items()}
    statuses = {metric["status"] for metric in overall.values()}
    incomplete_fold = any(not fold["eligible_rows"] or not fold["training_shapes"] for fold in folds.values())
    if "FAIL" in statuses:
        verdict = "FAIL"
    elif statuses == {"PASS"} and not incomplete_fold:
        verdict = "PASS"
    else:
        verdict = "INCONCLUSIVE"
    return {"source_commit": SWEEP_COMMIT, "workload": "historical closed-loop, measured on a shared GPU",
            "median_ape_limit": APE_LIMIT, "verdict": verdict, "folds": folds,
            "overall": overall, "excluded": excluded}


def load_published():
    rows = {}
    for shape in SHAPES:
        path = f"results/sweep/points_{shape}.csv"
        data = subprocess.check_output(["git", "show", f"{SWEEP_COMMIT}:{path}"], cwd=ROOT, encoding="utf-8")
        rows[shape] = list(csv.DictReader(io.StringIO(data)))
    return rows


def main():
    from twin.f1_curves import fit_shape_rows, predict_rows, fit_response_rows, predict_response_rows

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=("legacy", "candidate"), default="candidate")
    args = parser.parse_args()
    cross = ({"fit_cross": fit_response_rows, "predict_cross": predict_response_rows}
             if args.model == "candidate" else {})
    report = audit(load_published(), fit_shape=fit_shape_rows, predict=predict_rows, **cross)
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
