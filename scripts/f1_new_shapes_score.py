"""Score F1 v2's error band and the simulator's point error once, on new shapes: J9 (tier H) or the holiday sweep (tier J).

Plans: docs/evidence/f1_j9_prereg.md and docs/evidence/f1_holiday_prereg.md. Nothing is fitted here.

    python scripts/f1_new_shapes_score.py --plan H        # predictions, before the run
    python scripts/f1_new_shapes_score.py <sweepdir>      # the verdict, once
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
import json
import math
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from b200.f1_clean_sweep import CLEAN_KV_TOKENS, schedule  # noqa: E402
from scripts import engine_sim_score as sim  # noqa: E402
from scripts.gpu_alone import require_alone  # noqa: E402
from twin import f1_sim  # noqa: E402

CELLS = {"H": {"random": 12}, "J": {"random": 54, "fixed": 36}}
NEEDED = {"H": {"all": 10, "random": 10}, "J": {"all": 79, "random": 44, "fixed": 29}}  # inside the band
ERROR = {"random": sim.BAR["G"], "fixed": sim.BAR["F"]}  # median error of the simulator, as on J8 and J7
WIDE = 4  # upper over lower end


def predict(cell, kv_tokens):
    """One row. A light cell is outside the range of the band: shown, not counted."""
    level = cell.rate or cell.concurrency
    band = f1_sim.predict(*cell.shape, **{"rate" if cell.rate else "concurrency": level}, kv_tokens=kv_tokens)
    # The simulator gets the arrival times of the run itself. F1 cannot know them, so its band covers 16 other sequences.
    point = sim.random_arrivals(cell.shape, level, kv_tokens, cell.seed) if cell.rate else band.p95_s
    low, high = f1_sim.FITTED["load"]
    kind = "random" if cell.rate else "fixed" if low <= band.load <= high else "light"
    return {"key": cell.key, "shape": cell.shape, "kind": kind, "level": level, "simulated_p95_s": point,
            "low_s": band.low_s, "high_s": band.high_s}


def predictions(tier, kv_tokens):
    cells = sorted(schedule(kv_tokens, tier), key=lambda c: (c.shape, c.rate is None, c.rate or c.concurrency))
    with ProcessPoolExecutor() as pool:
        rows = list(pool.map(predict, cells, [kv_tokens] * len(cells)))
    if {kind: sum(row["kind"] == kind for row in rows) for kind in ERROR} != {"fixed": 0, **CELLS[tier]}:
        raise ValueError(f"the plan of tier {tier} needs {CELLS[tier]} cells")
    return rows


def verdict(tier, rows):
    """rows: predictions with `actual_p95_s`. Two verdicts: F1's band, and the simulator's point error."""
    rows = [{**row, "inside": row["low_s"] <= row["actual_p95_s"] <= row["high_s"],
             "error": abs(row["simulated_p95_s"] / row["actual_p95_s"] - 1)} for row in rows]
    groups = {kind: [row for row in rows if row["kind"] == kind] for kind in ("random", "fixed", "light")}
    groups["all"] = groups["random"] + groups["fixed"]
    groups["narrow"] = [row for row in groups["all"] if row["high_s"] <= WIDE * row["low_s"]]
    summary = {name: {"cells": len(group), "inside": sum(row["inside"] for row in group),
                      "below": sum(row["actual_p95_s"] < row["low_s"] for row in group),
                      "above": sum(row["actual_p95_s"] > row["high_s"] for row in group),
                      "median_error": median(row["error"] for row in group)} for name, group in groups.items() if group}
    band = all(summary[name]["inside"] >= needed for name, needed in NEEDED[tier].items())
    point = all(summary[kind]["median_error"] <= ERROR[kind] for kind in CELLS[tier])
    return {"tier": tier, "band": "PASS" if band else "FAIL", "simulator": "PASS" if point else "FAIL",
            "needed": NEEDED[tier], "error_limit": {kind: ERROR[kind] for kind in CELLS[tier]}, "groups": summary, "cells": rows}


def score(sweep):
    manifest = json.loads((sweep / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    tier, recorded = manifest["settings"]["tier"], manifest["cells"]
    if (tier not in CELLS or manifest["status"] != "COMPLETE" or "reason" in manifest
            or tier == "H" and any(cell["status"] != "complete" for cell in recorded.values())):
        raise ValueError("needs a COMPLETE tier H or tier J sweep: nothing is scored")
    require_alone(sweep)
    rows = predictions(tier, manifest["kv_cache_tokens"])
    if {row["key"] for row in rows} != set(recorded):
        raise ValueError("the measured cells are not those of the plan: nothing is scored")
    for row in rows:
        if recorded[row["key"]]["status"] in ("invalid", "incomplete"):  # Tier J: it failed by itself, which counts as a miss.
            row["actual_p95_s"] = math.inf
            continue
        with (sweep / recorded[row["key"]]["point"]).open(encoding="utf-8-sig", newline="") as file:
            point, = csv.DictReader(file)
        row["actual_p95_s"] = float(point["ttft_p95_s_client"])
        if point["valid"] != "True" or not 0 < row["actual_p95_s"] < math.inf:
            raise ValueError(f"{row['key']}: invalid cell: nothing is scored")
    return verdict(tier, rows)


def table_row(row):
    return (f"| {row['shape'][0]} | {row['shape'][1]} | {row['kind']} | {row['level']} | {row['simulated_p95_s']:.2f} | "
            f"{row['low_s']:.2f} to {row['high_s']:.2f} |")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sweep", type=Path, nargs="?")
    parser.add_argument("--plan", choices=CELLS)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    if args.plan:
        print("| Prompt | Output | Kind | Clients or requests/s | Simulated TTFT p95 (s) | Band (s) |\n|---:|---:|---|---:|---:|---:|")
        for row in predictions(args.plan, CLEAN_KV_TOKENS):
            print(table_row(row))
        return 0
    if args.sweep is None:
        parser.error("give a sweep directory or --plan")
    result = score(args.sweep)
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Tier {result['tier']}: F1 v2 band {result['band']} (needs {result['needed']}), simulator {result['simulator']} (limits {result['error_limit']})")
    for name, group in result["groups"].items():
        print(f"  {name}: {group['inside']} of {group['cells']} inside, {group['below']} below, {group['above']} above, "
              f"median error {group['median_error']:.1%}")
    return 0 if result["band"] == result["simulator"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
