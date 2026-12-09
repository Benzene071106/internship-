"""Summarize the three DGX control reports."""
import argparse
import json
import os
from pathlib import Path

from .b200_gateway_results import CONTROLS


EXPECTED = {"aa": "PASS, |delta| < 3 ms", "delay10": "FAIL, 7-13 ms", "none": "PASS or INCONCLUSIVE"}


def control_ok(control, verdict, delta):
    if control == "none":
        return verdict in ("PASS", "INCONCLUSIVE")
    if delta is None:
        return False
    if control == "aa":
        return verdict == "PASS" and abs(delta) < 3
    return control == "delay10" and verdict == "FAIL" and 7 <= delta <= 13


def summary(out, duration=None, controls=tuple(CONTROLS)):
    if duration is None:
        duration = int(os.environ.get("CONTROL_DURATION", "60"))
    print("| control | TTFT delta ms | noise % | verdict | expected | OK? |")
    print("|---|---:|---:|---|---|---|")
    success = True
    for control in controls:
        delta = noise = None
        try:
            data = json.loads((out / control / "acceptance.json").read_text(encoding="utf-8"))
            row, = data["rows"]
            if data["control"] != control or row["rate"] != 10 or data["duration_s"] != duration:
                raise ValueError("unexpected workload")
            metric = row["metrics"]["ttft_p95_ms"]
            delta, noise = metric.get("delta_ms"), metric["noise_pct"]
            verdict = data["verdict"] if row["valid"] else "INVALID"
        except (OSError, ValueError, TypeError, KeyError):
            verdict = "ERROR"
        ok = control_ok(control, verdict, delta)
        success = success and ok
        values = ["n/a" if x is None else f"{x:.3f}" for x in (delta, noise)]
        print("| " + " | ".join([control, *values, verdict, EXPECTED[control].replace("|delta|", "abs(delta)"),
                                 "yes" if ok else "no"]) + " |")
    return success


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--duration", type=int)
    parser.add_argument("--controls", nargs="+", choices=CONTROLS, default=tuple(CONTROLS))
    args = parser.parse_args()
    raise SystemExit(not summary(args.out, args.duration, args.controls))
