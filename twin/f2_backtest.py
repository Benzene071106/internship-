"""Backtest the F2 pre-flight verdict on shapes the model never saw.

For each of the four historical B200 shapes, the full nested procedure (inner model
selection + fit) runs on the other three shapes only. The held-out shape's points are
then judged exactly the way F2 judges a proposed change: RISKY when the upper TTFT
prediction exceeds the group SLO (or concurrency exceeds KV capacity), otherwise PASS.
Each verdict is compared with what the B200 actually measured.

The dangerous error is a *missed breach*: F2 says PASS but the measured p95 broke the SLO.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import f1_nested
from . import f1_validation as audit

SLO_TARGETS_S = (3.0, 5.0)  # configs/slos.yaml: ChatGPT groups 3 s, GPT-4 groups 5 s


def verdict_rows(points, config):
    nested, choices, _, _ = f1_nested.outer_evaluation(points, config)
    rows = []
    for result in nested:
        p = result.point
        upper = max(result.estimate, result.high)
        for target in SLO_TARGETS_S:
            risky = p.load > 1 or upper > target
            rows.append({
                "shape": p.shape, "concurrency": p.c, "slo_s": target,
                "measured_p95_s": round(p.ttft, 4), "predicted_p95_s": round(result.estimate, 4),
                "predicted_upper_s": round(upper, 4), "within_upper": p.ttft <= upper,
                "verdict": "RISKY" if risky else "PASS", "breached": p.ttft > target,
            })
    return rows, {shape: s.name for shape, s in choices.items()}


def summarize(rows):
    def count(pred):
        return sum(1 for r in rows if pred(r))
    by_point = {(r["shape"], r["concurrency"]): r for r in rows}
    return {
        "judgements": len(rows),
        "held_out_points": len(by_point),
        "correct": count(lambda r: (r["verdict"] == "RISKY") == r["breached"]),
        "missed_breaches": count(lambda r: r["verdict"] == "PASS" and r["breached"]),
        "false_alarms": count(lambda r: r["verdict"] == "RISKY" and not r["breached"]),
        "caught_breaches": count(lambda r: r["verdict"] == "RISKY" and r["breached"]),
        "breaches": count(lambda r: r["breached"]),
        "upper_covers_measured": sum(1 for r in by_point.values() if r["within_upper"]),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", type=Path, default=Path("docs/evidence/f2_backtest.json"))
    args = parser.parse_args(argv)
    points, excluded, _ = audit.screen(audit.load_sweep())
    f1_nested.verify_published_cohort(points, excluded)
    rows, choices = verdict_rows(points, f1_nested.load_config())
    summary = summarize(rows)
    args.json.write_text(json.dumps({"source_commit": audit.PUBLISHED, "slo_targets_s": SLO_TARGETS_S,
                                     "selected_per_fold": choices, "summary": summary, "rows": rows},
                                    indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
