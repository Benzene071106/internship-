"""Score the F2 v3 test once on a COMPLETE tier F sweep (docs/evidence/f2_v3_prereg.md).

The bound is the F1 point prediction times U(load, prompt, output). U was fitted once, before tier F, on the 65 independent
cells already measured (scripts/f2_v3_fit.py). Nothing is refitted or retuned here.
"""
import argparse
import json
import math
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import f1_clean_score as f1, one_run_score as v1  # noqa: E402
from twin import f1_nested as nested  # noqa: E402

CELLS = 25
TARGETS = (10.0, 20.0)
LOADS = (0.5, 0.75, 1.0, 1.5, 2.0)
# log of the upper envelope of actual/predicted at each nominal load: alpha + beta * feature. The feature is
# log(prompt / 1024) at load 1.0, log(output / 256) at loads 1.5 and 2.0, and absent below load 1.
FEATURE = {0.5: None, 0.75: None, 1.0: "p", 1.5: "o", 2.0: "o"}
COEF = {0.5: (-0.2211,), 0.75: (-0.0299,), 1.0: (0.2881, 0.2452), 1.5: (0.4216, 0.3859), 2.0: (0.3096, 0.3723)}
MARGIN_LOW, MARGIN_HIGH = 1.10, 1.40  # loads up to 1.0, loads 1.5 and 2.0


def feature(name, prompt, output):
    return math.log(prompt / 1024) if name == "p" else math.log(output / 256)


def factor_at(load, prompt, output):
    x = [feature(FEATURE[load], prompt, output)] if FEATURE[load] else []
    log_u = COEF[load][0] + sum(b * v for b, v in zip(COEF[load][1:], x))
    return max(1.0, math.exp(log_u) * (MARGIN_LOW if load <= 1.0 else MARGIN_HIGH))


def knots_for_shape(prompt, output):
    return tuple((load, factor_at(load, prompt, output)) for load in LOADS)


def knots_for(point):
    prompt, output = map(int, re.fullmatch(r"p(\d+)_o(\d+)", point.shape).groups())
    return knots_for_shape(prompt, output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sweep", type=Path)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    points = f1.load_clean(args.sweep, tier="F", expected=CELLS)
    predict = f1.frozen_model()
    pairs = [(p, nested.finite_prediction(predict(p))) for p in points]
    verdict = v1.f2_verdict(pairs, None, None, TARGETS, knots_for)
    low = [r for r in verdict["cells_detail"] if r["load"] <= 1.01]
    over = [r for r in verdict["cells_detail"] if r["load"] > 1.01]
    median = lambda rows: sorted(r["upper_s"] / r["actual_p95_s"] for r in rows)[len(rows) // 2]  # noqa: E731
    info = {"median_upper_over_actual_load_le_1": median(low), "median_upper_over_actual_overload": median(over),
            "max_upper_over_actual": max(r["upper_s"] / r["actual_p95_s"] for r in verdict["cells_detail"])}
    out = {"f2_v3": verdict, "informational": info, "coef": COEF, "margins": [MARGIN_LOW, MARGIN_HIGH],
           "f1_informational": f1.summarize(pairs), "targets": TARGETS}
    text = json.dumps(out, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if args.json_out:
        args.json_out.write_text(text, encoding="utf-8", newline="\n")
    print(f"F2 v3: {verdict['verdict']}  conditions {verdict['conditions']}  covered {verdict['covered']}/{verdict['cells']}"
          f"  passes {verdict['passes']}  missed {verdict['missed_breaches']}  "
          f"false alarms {verdict['false_alarms']}/{verdict['non_breach_judgements']}  "
          f"median upper/actual {verdict['median_upper_over_actual']:.3f}")
    return 0 if verdict["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
