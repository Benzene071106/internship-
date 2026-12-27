"""Score F2 v4b and v4 for fixed clients at light load on tier I (DGX job J10). Plan: docs/evidence/f2_light_prereg.md.

--plan prints the estimates. With a COMPLETE sweep it scores once. Nothing is fitted here. Both rules are given the shape
without the extra prompt token, for both cells of a pair: that is what a person would state.
"""
import argparse
import csv
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200.f1_clean_sweep import PAIRS, schedule  # noqa: E402
from scripts.engine_sim_score import STARTUP_KV  # noqa: E402
from scripts.gpu_alone import require_alone  # noqa: E402
from twinloop import f2_v4 as v4, f2_v4b as v4b  # noqa: E402

TARGETS = {"ttft": (3.0, 5.0), "itl": (0.05, 0.1)}  # configs/slos.yaml
SLOWER = {(704, 544): "ttft", (1088, 512): "ttft", (448, 96): "itl", (704, 192): "itl", (1216, 96): "itl",
          (1280, 544): "itl", (1600, 576): "itl"}  # what one more token should slow down; (832, 544) is the control
RATIO_MIN, SLOWER_MIN, COVERED_MIN = 1.2, 5, 31  # of 7 pairs, of 32 values


def load(sweep):
    """{(shape as measured): {metric: measured}}, KV capacity"""
    manifest = json.loads((sweep / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    planned = {(c.shape, c.concurrency) for c in schedule(manifest["kv_cache_tokens"], "I")}
    cells = manifest["cells"].values()
    if (manifest["status"] != "COMPLETE" or "reason" in manifest or manifest["settings"]["tier"] != "I"
            or any(c["status"] != "complete" for c in cells) or {(tuple(c["shape"]), c["concurrency"]) for c in cells} != planned):
        raise ValueError("needs a COMPLETE tier I sweep: nothing is scored")
    require_alone(sweep)
    measured = {}
    for cell in cells:
        with (sweep / cell["point"]).open(encoding="utf-8-sig", newline="") as file:
            row, = csv.DictReader(file)
        values = {"ttft": float(row["ttft_p95_s_client"]), "itl": float(row["itl_p95_s_client"])}
        if row["valid"] != "True" or not all(0 < v < float("inf") for v in values.values()):
            raise ValueError(f"{cell['point']}: invalid cell")
        measured[tuple(cell["shape"])] = values
    return measured, manifest["kv_cache_tokens"]


def verdict(measured, config, kv_tokens=STARTUP_KV):
    rules, pairs = {}, {}
    for (prompt, output), metric in SLOWER.items():
        pairs[f"p{prompt}_o{output}"] = measured[prompt + 1, output][metric] / measured[prompt, output][metric]
    for name, rule in (("v4b", v4b), ("v4", v4)):
        rows = []
        for (prompt, output), clients in PAIRS.items():
            estimates = rule.predict(prompt, output, clients, config, kv_tokens)
            rows += [{"shape": (prompt + extra, output), "clients": clients, "metric": m, "measured_s": measured[prompt + extra, output][m],
                      "lower_s": e.lower, "upper_s": e.upper, "answers": {str(t): v4.judge(e, t) for t in TARGETS[m]}}
                     for extra in (0, 1) for m, e in estimates.items()]
        answers = [(a, r["measured_s"] <= float(t)) for r in rows for t, a in r["answers"].items()]
        rules[name] = {"covered": sum(r["measured_s"] <= r["upper_s"] for r in rows), "values": len(rows),
                       "wrong_pass": sum(a == "PASS" and not met for a, met in answers),
                       "wrong_risky": sum(a == "RISKY" and met for a, met in answers),
                       "borderline": sum(a == "BORDERLINE" for a, _ in answers), "judgements": len(answers), "cells": rows}
    conditions = {"effect_is_real": sum(r >= RATIO_MIN for r in pairs.values()) >= SLOWER_MIN,
                  "covered": rules["v4b"]["covered"] >= COVERED_MIN, "no_wrong_pass": rules["v4b"]["wrong_pass"] == 0}
    return {"verdict": "PASS" if all(conditions.values()) else "FAIL", "conditions": conditions, "slowdown_with_one_more_token": pairs, "rules": rules}


def table(config):
    lines = ["| Prompt | Output | Clients | Load | TTFT p95, v4 (s) | v4b upper | 3 s | 5 s | ITL p95, v4 (ms) | v4b upper | 50 ms | 100 ms |",
             "|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---|---|"]
    for (prompt, output), clients in PAIRS.items():
        old, new = (rule.predict(prompt, output, clients, config) for rule in (v4, v4b))
        parts = [f"{prompt}", f"{output}", f"{clients}", f"{clients * (prompt + output) / STARTUP_KV:.2f}"]
        for m, unit, digits in (("ttft", 1, 2), ("itl", 1000, 0)):
            parts += [f"{old[m].lower * unit:.{digits}f} to {old[m].upper * unit:.{digits}f}", f"{new[m].upper * unit:.{digits}f}"]
            for t in TARGETS[m]:
                a, b = v4.judge(old[m], t), v4.judge(new[m], t)
                parts.append(a if a == b else f"{a}, v4b {b}")
        lines.append("| " + " | ".join(parts) + " |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sweep", type=Path, nargs="?")
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    if args.plan:
        print(table(v4.load_config()))
        return 0
    if args.sweep is None:
        parser.error("give a sweep directory or --plan")
    measured, kv_tokens = load(args.sweep)
    result = verdict(measured, v4.load_config(), kv_tokens)
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"F2 v4b, fixed clients at light load: {result['verdict']}  {result['conditions']}")
    for name, r in result["rules"].items():
        print(f"  {name}: covered {r['covered']}/{r['values']}  wrong PASS {r['wrong_pass']}  wrong RISKY {r['wrong_risky']}  BORDERLINE {r['borderline']}/{r['judgements']}")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
