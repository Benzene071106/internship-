"""Score the F2 v2 test once on a COMPLETE tier E sweep (docs/evidence/f2_v2_prereg.md).

Same conditions and bars as the one-run F2 test; only the knots (refit on the 55 cells already measured) and the SLO
targets differ. No refitting or retuning here.
"""
import argparse
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import f1_clean_score as f1, one_run_score as v1  # noqa: E402
from twin import f1_nested as nested  # noqa: E402

CELLS = 25
# Largest observed actual/predicted TTFT p95 at each nominal load over the 55 cells already measured:
# the 30 first-confirmation cells and the 25 one-run cells (docs/evidence/f2_v2_prereg.md).
RATIO_MAX = ((0.5, 0.7676), (0.75, 0.953), (1.0, 1.2333), (1.5, 1.4202), (2.0, 1.2888))
HEADROOM = 1.10
TARGETS = (10.0, 20.0)
KNOTS = tuple((load, max(1.0, math.ceil(ratio * HEADROOM * 1000) / 1000)) for load, ratio in RATIO_MAX)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sweep", type=Path)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    points = f1.load_clean(args.sweep, tier="E", expected=CELLS)
    predict = f1.frozen_model()
    pairs = [(p, nested.finite_prediction(predict(p))) for p in points]
    verdict = v1.f2_verdict(pairs, None, KNOTS, TARGETS)
    out = {"f2_v2": verdict, "f1_informational": f1.summarize(pairs), "knots": KNOTS, "targets": TARGETS}
    text = json.dumps(out, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if args.json_out:
        args.json_out.write_text(text, encoding="utf-8", newline="\n")
    print(f"F2 v2: {verdict['verdict']}  conditions {verdict['conditions']}  covered {verdict['covered']}/{verdict['cells']}"
          f"  passes {verdict['passes']}  missed {verdict['missed_breaches']}  "
          f"false alarms {verdict['false_alarms']}/{verdict['non_breach_judgements']}  "
          f"median upper/actual {verdict['median_upper_over_actual']:.3f}")
    return 0 if verdict["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
