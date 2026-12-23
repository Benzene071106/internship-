"""Score the error band of F1 v2 once, on J7 (tier F) or J8 (tier G). Plan: docs/evidence/f1_sim_prereg.md.

The point predictions are the simulator's and are scored by scripts/engine_sim_score.py. This asks whether the band that F1
shows around them is honest. The sealed tier G cells are not opened. Run: python scripts/f1_sim_band_score.py <sweepdir>
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import engine_sim_score as sim  # noqa: E402
from twin import f1_sim  # noqa: E402

NEEDED = {"F": 21, "G": 16}  # of 25 and 20 cells


def band(tier, shape, level, kv_tokens):
    result = f1_sim.predict(*shape, **{"rate" if tier == "G" else "concurrency": level}, kv_tokens=kv_tokens)
    return result.p95_s, result.low_s, result.high_s


def score(scored, kv_tokens):
    tier, cells = scored["tier"], []
    for row in scored["cells"]:
        p95, low, high = band(tier, row["shape"], row["level"], kv_tokens)
        cells.append({"shape": row["shape"], "level": row["level"], "actual_p95_s": row["actual_p95_s"], "predicted_p95_s": p95,
                      "low_s": low, "high_s": high, "inside": low <= row["actual_p95_s"] <= high})
    inside = sum(cell["inside"] for cell in cells)
    return {"tier": tier, "verdict": "PASS" if inside >= NEEDED[tier] else "FAIL", "inside": inside, "needed": NEEDED[tier], "cells": cells}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sweep", type=Path, nargs="?")
    parser.add_argument("--plan", choices=("F", "G"))
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    if args.plan:
        print("| Prompt | Output | Clients or requests/s | TTFT p95 (s) | Band (s) |\n|---:|---:|---:|---:|---:|")
        for shape, _, level, _ in sim.cells(args.plan, sim.STARTUP_KV):
            p95, low, high = band(args.plan, shape, level, sim.STARTUP_KV)
            print(f"| {shape[0]} | {shape[1]} | {level} | {p95:.2f} | {low:.2f} to {high:.2f} |")
        return 0
    if args.sweep is None:
        parser.error("give a sweep directory or --plan")
    kv_tokens = json.loads((args.sweep / "f1_grid_manifest.json").read_text(encoding="utf-8"))["kv_cache_tokens"]
    result = score(sim.score(args.sweep), kv_tokens)
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"F1 v2 band, tier {result['tier']}: {result['verdict']}, {result['inside']} of {len(result['cells'])} inside (needs {result['needed']})")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
