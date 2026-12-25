"""Run the F2 preflight on proposed serving changes and fail on RISKY or BLOCK.

Each file in changes/ (or the paths given) is one proposed change: shape,
concurrency, SLO group and serving configuration. The gate evaluates it against
the reviewed serving configuration with the locked F1 model and records the
verdict in the audit store.

Exit status: 1 when any change is RISKY or BLOCK, or a file cannot be read.
UNKNOWN passes with a warning: F1 has no clean approval yet, and --rule v4 says it
where no GPU test covers the change. Pass --strict to fail on UNKNOWN as well.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAIL = {"RISKY", "BLOCK", "BORDERLINE"}  # BORDERLINE comes from --rule v4 only


def _no_constant(name):
    raise ValueError(f"{name} is not a number")


def evaluate_changes(paths, serving_path, audit_path, strict=False, rule="f1"):
    from twinloop.audit import SQLiteAuditStore
    from twinloop import f2_preflight, f2_v4
    from twinloop.mechanism import Mechanism

    mechanism = Mechanism.from_config(json.loads(Path(serving_path).read_text(encoding="utf-8")))
    Path(audit_path).parent.mkdir(parents=True, exist_ok=True)
    store = SQLiteAuditStore(Path(audit_path))
    rows, failed = [], False
    for path in paths:
        try:
            change = json.loads(Path(path).read_text(encoding="utf-8"), parse_constant=_no_constant)
        except (OSError, ValueError) as exc:
            rows.append((str(path), "ERROR", f"unreadable change file: {exc}", None))
            failed = True
            continue
        inputs = dict(mechanism=mechanism, slo_path=ROOT / "configs/slos.yaml",
                      gate_path=ROOT / "configs/f1_gate_state.json", audit=store)
        result = (f2_v4.evaluate(change, **inputs) if rule == "v4" else
                  f2_preflight.evaluate(change, lock_path=ROOT / "configs/f1_deployment_lock.json", **inputs))
        verdict = result["verdict"]
        upper = result["prediction"].get("ttft_upper_s")
        rows.append((str(path), verdict, result["reason"], upper))
        if verdict in FAIL or (strict and verdict != "PASS"):
            failed = True
    return rows, failed


SOURCE = {"f1": "the locked F1 model fitted on the historical B200 sweep", "v4": "the engine simulator (F2 v4)"}


def summary(rows, failed, strict, rule="f1"):
    lines = ["## F2 preflight gate", "",
             "| Change | Verdict | Upper TTFT p95 (s) | Reason |", "|---|---|---:|---|"]
    for path, verdict, reason, upper in rows:
        try:
            path = Path(path).resolve().relative_to(ROOT).as_posix()
        except ValueError:
            pass
        shown = f"{upper:.3f}" if isinstance(upper, (int, float)) else "-"
        lines.append(f"| `{path}` | **{verdict}** | {shown} | {reason} |")
    if not rows:
        lines.append("| (no change files) | - | - | - |")
    lines += ["", "Result: **" + ("FAILED" if failed else "passed") + "**"
              + (" (strict: UNKNOWN fails)" if strict else " (UNKNOWN is advisory)" if rule == "v4" else " (UNKNOWN is advisory while F1 is CANDIDATE)"),
              "", f"Predictions come from {SOURCE[rule]}; "
              "they are model estimates, not measurements."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("changes", nargs="*", type=Path,
                        help="change JSON files (default: changes/*.json)")
    parser.add_argument("--serving", type=Path, default=ROOT / "configs/serving_b200.json")
    parser.add_argument("--audit", type=Path, default=ROOT / "out/f2-gate/audit.sqlite")
    parser.add_argument("--strict", action="store_true", help="also fail on UNKNOWN")
    parser.add_argument("--rule", choices=SOURCE, default="f1", help="v4 judges any measured-region shape with the simulator")
    args = parser.parse_args(argv)
    paths = args.changes or sorted((ROOT / "changes").glob("*.json"))
    rows, failed = evaluate_changes(paths, args.serving, args.audit, args.strict, args.rule)
    text = summary(rows, failed, args.strict, args.rule)
    print(text)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
