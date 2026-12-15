"""Run the F2 preflight on proposed serving changes and fail on RISKY or BLOCK.

Each file in changes/ (or the paths given) is one proposed change: shape,
concurrency, SLO group and serving configuration. The gate evaluates it against
the reviewed serving configuration with the locked F1 model and records the
verdict in the audit store.

Exit status: 1 when any change is RISKY or BLOCK, or a file cannot be read.
UNKNOWN passes with a warning, because F1 has no clean approval yet; pass
--strict to fail on UNKNOWN as well.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAIL = {"RISKY", "BLOCK"}


def evaluate_changes(paths, serving_path, audit_path, strict=False):
    from twinloop.audit import SQLiteAuditStore
    from twinloop.f2_preflight import evaluate
    from twinloop.mechanism import Mechanism

    mechanism = Mechanism.from_config(json.loads(Path(serving_path).read_text(encoding="utf-8")))
    Path(audit_path).parent.mkdir(parents=True, exist_ok=True)
    store = SQLiteAuditStore(Path(audit_path))
    rows, failed = [], False
    for path in paths:
        try:
            change = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            rows.append((str(path), "ERROR", f"unreadable change file: {exc}", None))
            failed = True
            continue
        result = evaluate(change, mechanism=mechanism, slo_path=ROOT / "configs/slos.yaml",
                          gate_path=ROOT / "configs/f1_gate_state.json",
                          lock_path=ROOT / "configs/f1_deployment_lock.json", audit=store)
        verdict = result["verdict"]
        upper = result["prediction"].get("ttft_upper_s")
        rows.append((str(path), verdict, result["reason"], upper))
        if verdict in FAIL or (strict and verdict != "PASS"):
            failed = True
    return rows, failed


def summary(rows, failed, strict):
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
              + (" (strict: UNKNOWN fails)" if strict else " (UNKNOWN is advisory while F1 is CANDIDATE)"),
              "", "Predictions come from the locked F1 model fitted on the historical B200 sweep; "
              "they are model estimates, not measurements."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("changes", nargs="*", type=Path,
                        help="change JSON files (default: changes/*.json)")
    parser.add_argument("--serving", type=Path, default=ROOT / "configs/serving_b200.json")
    parser.add_argument("--audit", type=Path, default=ROOT / "out/f2-gate/audit.sqlite")
    parser.add_argument("--strict", action="store_true", help="also fail on UNKNOWN")
    args = parser.parse_args(argv)
    paths = args.changes or sorted((ROOT / "changes").glob("*.json"))
    rows, failed = evaluate_changes(paths, args.serving, args.audit, args.strict)
    text = summary(rows, failed, args.strict)
    print(text)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
