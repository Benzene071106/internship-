"""Score F2 v4 on tier J (DGX job J11), three verdicts from one sweep. Plan and pass marks: docs/evidence/j11_prereg.md.

--plan prints the estimates and answers. With the folder that `python -m b200.clean_cells --out` wrote it scores once.
Nothing is fitted here. A cell that failed by itself counts as infinitely slow.
"""
import argparse
from collections import Counter
import csv
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200.f1_clean_sweep import schedule  # noqa: E402
from scripts.engine_sim_score import STARTUP_KV  # noqa: E402
from scripts.gpu_alone import require_alone  # noqa: E402
from twinloop import f2_v4 as v4  # noqa: E402

SLO = {"ttft": (3.0, 5.0), "itl": (0.05, 0.1)}  # configs/slos.yaml
TARGETS = {"random": SLO, "light": SLO, "heavy": {"ttft": (5.0, 10.0, 20.0, 50.0), "itl": (0.1, 0.2, 0.4, 0.8)}}
COVERED_MIN, ACCURACY_MIN = 0.95, 0.95
BORDERLINE_MAX = {"random": 0.4, "heavy": 0.4}  # light load is expected to be mostly BORDERLINE
PASS_MIN = {"random": 20, "light": 8, "heavy": 20}  # fewer PASS answers would not test the claim "this is safe"


def group(cell):
    return "random" if cell.rate else "light" if cell.ratio < 0.49 else "heavy"


def estimate(cell, config, kv_tokens):
    level = cell.rate or cell.concurrency
    return v4.predict(*cell.shape, level, config, kv_tokens, random_arrivals=bool(cell.rate))


def load(sweep, tier="J"):
    """{cell key: {metric: measured}}, KV tokens"""
    manifest = json.loads((sweep / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    if (manifest["status"] != "COMPLETE" or "reason" in manifest or manifest["settings"]["tier"] != tier
            or set(manifest["cells"]) != {c.key for c in schedule(manifest["kv_cache_tokens"], tier)}
            or any(c["status"] not in ("complete", "incomplete", "invalid") for c in manifest["cells"].values())):
        raise ValueError(f"needs the COMPLETE tier {tier} folder of b200.clean_cells: nothing is scored")
    require_alone(sweep)
    measured = {}
    for key, cell in manifest["cells"].items():
        if cell["status"] != "complete":
            measured[key] = dict.fromkeys(SLO, math.inf)
            continue
        with (sweep / cell["point"]).open(encoding="utf-8-sig", newline="") as file:
            row, = csv.DictReader(file)
        measured[key] = {"ttft": float(row["ttft_p95_s_client"]), "itl": float(row["itl_p95_s_client"])}
        if row["valid"] != "True" or not all(0 < v < math.inf for v in measured[key].values()):
            raise ValueError(f"{key}: invalid point in a complete cell")
    return measured, manifest["kv_cache_tokens"]


def verdicts(measured, config, kv_tokens=STARTUP_KV):
    rows = {name: [] for name in TARGETS}
    for cell in schedule(kv_tokens, "J"):
        name = group(cell)
        for metric, e in estimate(cell, config, kv_tokens).items():
            rows[name].append({"cell": cell.key, "metric": metric, "measured_s": measured[cell.key][metric], "lower_s": e.lower,
                               "upper_s": e.upper, "answers": {str(t): v4.judge(e, t) for t in TARGETS[name][metric]}})
    result = {}
    for name, values in rows.items():
        answers = [(answer, r["measured_s"] <= float(t)) for r in values for t, answer in r["answers"].items()]
        count = Counter(answer for answer, _ in answers)
        decided = [(answer == "PASS") == met for answer, met in answers if answer != "BORDERLINE"]
        covered = sum(r["measured_s"] <= r["upper_s"] for r in values)
        wrong_pass = sum(answer == "PASS" and not met for answer, met in answers)
        accuracy = sum(decided) / len(decided) if decided else 0.0
        conditions = {"covered": covered >= COVERED_MIN * len(values), "no_wrong_pass": wrong_pass == 0,
                      "accurate_when_decided": accuracy >= ACCURACY_MIN, "enough_pass_answers": count["PASS"] >= PASS_MIN[name]}
        if name in BORDERLINE_MAX:
            conditions["useful"] = count["BORDERLINE"] <= BORDERLINE_MAX[name] * len(answers)
        result[name] = {"verdict": "PASS" if all(conditions.values()) else "FAIL", "conditions": conditions, "covered": covered,
                        "values": len(values), "judgements": len(answers), "answers": dict(count), "wrong_pass": wrong_pass,
                        "accuracy_when_decided": accuracy, "failed_cells": sum(math.isinf(r["measured_s"]) for r in values) // 2,
                        "cells": [{**r, "measured_s": None if math.isinf(r["measured_s"]) else r["measured_s"]} for r in values]}
    return result


def table(config):
    lines = ["| Group | Prompt | Output | Requests/s or clients | Share | TTFT p95 (s) | Answers | ITL p95 (ms) | Answers |", "|---|---:|---:|---:|---:|---:|---|---:|---|"]
    order = list(TARGETS)
    for cell in sorted(schedule(STARTUP_KV, "J"), key=lambda c: (order.index(group(c)), c.shape, c.ratio)):
        e, name = estimate(cell, config, STARTUP_KV), group(cell)
        letters = {m: " ".join(v4.judge(e[m], t)[0] for t in TARGETS[name][m]) for m in e}
        lines.append(f"| {name} | {cell.shape[0]} | {cell.shape[1]} | {cell.rate or cell.concurrency} | {cell.ratio:.2f} | {e['ttft'].lower:.2f} to "
                     f"{e['ttft'].upper:.2f} | {letters['ttft']} | {e['itl'].lower * 1000:.0f} to {e['itl'].upper * 1000:.0f} | {letters['itl']} |")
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
    result = verdicts(measured, v4.load_config(), kv_tokens)
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    for name, r in result.items():
        print(f"F2 v4, {name}: {r['verdict']}  {r['conditions']}  covered {r['covered']}/{r['values']}  answers {r['answers']}  "
              f"accuracy when decided {r['accuracy_when_decided']:.3f}  wrong PASS {r['wrong_pass']}  failed cells {r['failed_cells']}")
    return 0 if all(r["verdict"] == "PASS" for r in result.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
