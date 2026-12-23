"""Score F2 v4 for random arrivals on tier G (DGX job J8) or tier H (J9).

Plans and pass marks: docs/evidence/f2_rate_prereg.md and docs/evidence/f2_new_shapes_prereg.md.

--plan G or --plan H prints the ranges and answers. With a COMPLETE sweep it scores once. Nothing is fitted here.
"""
import argparse
import csv
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from b200.f1_clean_sweep import F2_FRACTIONS, F2_LOOP  # noqa: E402
from enginesim import Engine  # noqa: E402
from scripts.engine_sim_score import G_FRACTIONS, G_SHAPES, STARTUP_KV  # noqa: E402
from scripts.gpu_alone import require_alone  # noqa: E402
from twinloop import f2_v4 as v4  # noqa: E402

TARGETS = {"ttft": (3.0, 5.0), "itl": (0.05, 0.1)}  # configs/slos.yaml
GRID = {"G": (G_SHAPES, G_FRACTIONS), "H": (F2_LOOP, F2_FRACTIONS)}
COVERED_MIN, BORDERLINE_MAX = {"G": 38, "H": 23}, {"G": 32, "H": 19}  # of 40 and 24 values, of 80 and 48 judgements
ACCURACY_MIN = 0.95


def plan(tier, kv_tokens=STARTUP_KV):
    """The two sealed tier G shapes are not opened or predicted."""
    shapes, fractions = GRID[tier]
    for shape, most in shapes.items():
        for fraction in fractions:
            rate = round(fraction * most, 2)
            yield shape, rate, v4.raw_random(*shape, rate, Engine(kv_tokens=kv_tokens))


def estimates(simulated, config):
    margins = config["margins"]["light"]
    return {m: v4.Range(r.lower * margins[m][0], r.point, r.upper * margins[m][1]) for m, r in simulated.items()}


def verdict(cells, config, tier):
    """cells: (shape, rate, {metric: measured}, raw ranges)."""
    shapes, fractions = GRID[tier]
    if len(cells) != len(shapes) * len(fractions):
        raise ValueError(f"tier {tier} scoring needs {len(shapes) * len(fractions)} cells")
    rows = [{"shape": shape, "rate_per_s": rate, "metric": m, "measured_s": measured[m], "lower_s": e.lower, "point_s": e.point,
             "upper_s": e.upper, "answers": {str(t): v4.judge(e, t) for t in TARGETS[m]}}
            for shape, rate, measured, simulated in cells for m, e in estimates(simulated, config).items()]
    answers = [(answer, r["measured_s"] <= float(t)) for r in rows for t, answer in r["answers"].items()]
    decided = [(answer == "PASS") == met for answer, met in answers if answer != "BORDERLINE"]
    covered = sum(r["measured_s"] <= r["upper_s"] for r in rows)
    wrong_pass = sum(answer == "PASS" and not met for answer, met in answers)
    accuracy = sum(decided) / len(decided) if decided else 0.0
    conditions = {"covered": covered >= COVERED_MIN[tier], "no_wrong_pass": wrong_pass == 0, "accurate_when_decided": accuracy >= ACCURACY_MIN,
                  "useful": len(answers) - len(decided) <= BORDERLINE_MAX[tier]}
    return {"tier": tier, "verdict": "PASS" if all(conditions.values()) else "FAIL", "conditions": conditions, "covered": covered, "values": len(rows),
            "decided": len(decided), "judgements": len(answers), "accuracy_when_decided": accuracy, "wrong_pass": wrong_pass, "cells": rows}


def load(sweep):
    manifest = json.loads((sweep / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    tier = manifest["settings"]["tier"]
    if (tier not in GRID or manifest["status"] != "COMPLETE" or "reason" in manifest
            or any(c["status"] != "complete" for c in manifest["cells"].values())):
        raise ValueError("needs a COMPLETE tier G or tier H sweep: nothing is scored")
    require_alone(sweep)
    points = {(tuple(c["shape"]), c["rate"]): c["point"] for c in manifest["cells"].values()}
    cells = []
    for shape, rate, simulated in plan(tier, manifest["kv_cache_tokens"]):
        with (sweep / points[shape, rate]).open(encoding="utf-8-sig", newline="") as file:
            row, = csv.DictReader(file)
        measured = {"ttft": float(row["ttft_p95_s_client"]), "itl": float(row["itl_p95_s_client"])}
        if row["valid"] != "True" or not all(0 < v < float("inf") for v in measured.values()):
            raise ValueError(f"{points[shape, rate]}: invalid cell")
        cells.append((shape, rate, measured, simulated))
    return cells, tier


def score(sweep):
    cells, tier = load(sweep)
    return verdict(cells, v4.load_config(), tier)


def table(tier):
    config = v4.load_config()
    lines = ["| Prompt | Output | Requests/s | TTFT p95 (s) | 3 s | 5 s | ITL p95 (ms) | 50 ms | 100 ms |", "|---:|---:|---:|---:|---|---|---:|---|---|"]
    for shape, rate, simulated in plan(tier):
        t, i = estimates(simulated, config).values()
        lines.append(f"| {shape[0]} | {shape[1]} | {rate} | {t.lower:.2f} to {t.upper:.2f} | " + " | ".join(v4.judge(t, x) for x in TARGETS["ttft"])
                     + f" | {i.lower * 1000:.0f} to {i.upper * 1000:.0f} | " + " | ".join(v4.judge(i, x) for x in TARGETS["itl"]) + " |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sweep", type=Path, nargs="?")
    parser.add_argument("--plan", choices=GRID)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    if args.plan:
        print(table(args.plan))
        return 0
    if args.sweep is None:
        parser.error("give a sweep directory or --plan")
    result = score(args.sweep)
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"F2 v4 random arrivals, tier {result['tier']}: {result['verdict']}  {result['conditions']}  covered {result['covered']}/{result['values']}  decided "
          f"{result['decided']}/{result['judgements']}  accuracy when decided {result['accuracy_when_decided']:.3f}  wrong PASS {result['wrong_pass']}")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
