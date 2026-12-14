"""Summarize the three DGX control reports."""
import argparse
import json
import os
from pathlib import Path

from .b200_gateway_results import CONTROLS


EXPECTED = {"aa": "PASS, |delta| < 3 ms", "delay10": "FAIL, 7-13 ms above normal gateway",
            "none": "PASS or INCONCLUSIVE"}


def control_ok(control, verdict, delta, baseline=None):
    """Check one control. delay10 is judged net of the normal gateway's own TTFT delta.

    The injected 10 ms sits on top of the gateway's real overhead, so the raw delay10
    delta is 10 ms plus that overhead. Subtracting the normal ("none") arm's delta from
    the same bracket isolates the injected delay. Without a baseline the raw delta is used.
    """
    if control == "none":
        return verdict in ("PASS", "INCONCLUSIVE")
    if delta is None:
        return False
    if control == "aa":
        return verdict == "PASS" and abs(delta) < 3
    net = delta - baseline if baseline is not None else delta
    return control == "delay10" and verdict == "FAIL" and 7 <= net <= 13


def read_control(out, control, duration):
    try:
        data = json.loads((out / control / "acceptance.json").read_text(encoding="utf-8"))
        row, = data["rows"]
        if data["control"] != control or row["rate"] != 10 or data["duration_s"] != duration:
            raise ValueError("unexpected workload")
        metric = row["metrics"]["ttft_p95_ms"]
        verdict = data["verdict"] if row["valid"] else "INVALID"
        return verdict, metric.get("delta_ms"), metric["noise_pct"]
    except (OSError, ValueError, TypeError, KeyError):
        return "ERROR", None, None


def summary(out, duration=None, controls=tuple(CONTROLS)):
    if duration is None:
        duration = int(os.environ.get("CONTROL_DURATION", "60"))
    results = {control: read_control(out, control, duration) for control in controls}
    baseline = None
    if "none" in results and results["none"][0] in ("PASS", "INCONCLUSIVE"):
        baseline = results["none"][1]
    print("| control | TTFT delta ms | net of normal ms | noise % | verdict | expected | OK? |")
    print("|---|---:|---:|---:|---|---|---|")
    success = True
    for control in controls:
        verdict, delta, noise = results[control]
        ok = control_ok(control, verdict, delta, baseline if control == "delay10" else None)
        success = success and ok
        net = delta - baseline if control == "delay10" and None not in (delta, baseline) else None
        values = ["n/a" if x is None else f"{x:.3f}" for x in (delta, net, noise)]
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
