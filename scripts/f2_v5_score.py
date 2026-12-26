"""Score the candidate F2 v5 next to v4. Plan and pass marks: docs/evidence/f2_v5_prereg.md.

    python scripts/f2_v5_score.py K <folder of b200.clean_cells> [--json-out FILE]    DGX job J12
    python scripts/f2_v5_score.py J <folder of b200.clean_cells> [--json-out FILE]    DGX job J11
    python scripts/f2_v5_score.py K --plan                                            estimates and answers

Nothing is fitted here. A cell that failed by itself counts as infinitely slow.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200.f1_clean_sweep import schedule  # noqa: E402
from scripts.j11_f2_score import STARTUP_KV, TARGETS, group, load  # noqa: E402
from twinloop import f2_v4 as v4, f2_v5 as v5  # noqa: E402

COVERED_MIN = {("K", "random"): 46, ("J", "random"): 103, ("J", "heavy"): 35}  # of 48, 108 and 36 values
ADDED_MIN = 20  # J12 must still ask what it was drawn for if the KV cache differs a little


def judgements(tier, config, kv_tokens):
    """One row per value that v5 judges differently from v4: random arrivals, and TTFT of fixed clients under heavy load."""
    rows = []
    for cell in schedule(kv_tokens, tier):
        name = group(cell)
        if name == "light":
            continue
        old, new = (v.predict(*cell.shape, cell.rate or cell.concurrency, config, kv_tokens, random_arrivals=bool(cell.rate)) for v in (v4, v5))
        for metric in v4.TARGETS if name == "random" else ("ttft",):
            targets = TARGETS[name][metric]
            rows.append({"cell": cell.key, "group": name, "metric": metric, "lower_s": new[metric].lower, "upper_s": new[metric].upper,
                         "v4_upper_s": old[metric].upper, "answers": {str(t): v4.judge(new[metric], t) for t in targets},
                         "v4_answers": {str(t): v4.judge(old[metric], t) for t in targets}})
    return rows


def verdicts(tier, measured, rows):
    result = {}
    for name in dict.fromkeys(row["group"] for row in rows):
        mine = [{**row, "measured_s": measured[row["cell"]][row["metric"]]} for row in rows if row["group"] == name]
        answers = [(a, r["v4_answers"][t], r["measured_s"] <= float(t)) for r in mine for t, a in r["answers"].items()]
        added = [met for new, old, met in answers if (old, new) == ("BORDERLINE", "PASS")]
        covered = sum(r["measured_s"] <= r["upper_s"] for r in mine)
        wrong_pass = sum(new == "PASS" and not met for new, _, met in answers)
        conditions = {"covered": covered >= COVERED_MIN[tier, name], "no_wrong_pass": wrong_pass == 0}
        if tier == "K":
            conditions["asks_the_new_answers"] = len(added) >= ADDED_MIN
        result[name] = {"verdict": "PASS" if all(conditions.values()) else "FAIL", "conditions": conditions, "covered": covered, "values": len(mine),
                        "judgements": len(answers), "wrong_pass": wrong_pass, "wrong_risky": sum(new == "RISKY" and met for new, _, met in answers),
                        "added": len(added), "added_right": sum(added),
                        "answers": dict(Counter(new for new, _, _ in answers)), "v4_answers": dict(Counter(old for _, old, _ in answers)),
                        "v4_wrong_pass": sum(old == "PASS" and not met for _, old, met in answers),
                        "cells": [{**r, "measured_s": None if math.isinf(r["measured_s"]) else r["measured_s"]} for r in mine]}
    return result


def table(rows):
    lines = ["| Prompt, output, requests/s | TTFT p95 (s) | 3 s | 5 s | ITL p95 (ms) | 50 ms | 100 ms |", "|---|---:|---|---|---:|---|---|"]
    for cell in sorted({r["cell"] for r in rows}):
        by = {r["metric"]: r for r in rows if r["cell"] == cell}
        say = [f"**{a}**" if a != by[m]["v4_answers"][t] else a for m in ("ttft", "itl") for t, a in by[m]["answers"].items()]
        ttft, itl = by["ttft"], by["itl"]
        lines.append(f"| {cell.rsplit('-seed', 1)[0]} | {ttft['lower_s']:.2f} to {ttft['upper_s']:.2f} | {say[0]} | {say[1]} | "
                     f"{itl['lower_s'] * 1000:.0f} to {itl['upper_s'] * 1000:.0f} | {say[2]} | {say[3]} |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tier", choices=("J", "K"))
    parser.add_argument("sweep", type=Path, nargs="?")
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    if args.plan:
        print(table([r for r in judgements(args.tier, v4.load_config(), STARTUP_KV) if r["group"] == "random"]))
        return 0
    if args.sweep is None:
        parser.error("give a sweep directory or --plan")
    measured, kv_tokens = load(args.sweep, args.tier)
    result = verdicts(args.tier, measured, judgements(args.tier, v4.load_config(), kv_tokens))
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    for name, r in result.items():
        print(f"F2 v5, tier {args.tier}, {name}: {r['verdict']}  {r['conditions']}  covered {r['covered']}/{r['values']}  wrong PASS {r['wrong_pass']}  "
              f"new answers {r['added']}, right {r['added_right']}  answers {r['answers']}, v4 {r['v4_answers']}")
    return 0 if all(r["verdict"] == "PASS" for r in result.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
