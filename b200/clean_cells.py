"""Which cells of J7 or J8 were measured without a visitor on the GPU? Rule: docs/evidence/cell_rule_amendment.md.

    python -m b200.clean_cells <run> [<run> ...]               # what counts and what is missing
    python -m b200.clean_cells --out <new folder> <run> ...    # one sweep folder of the counting cells, for the scorers

Only GPU samples and run records are read here, never a latency.

Tiers I, J and K (docs/evidence/j11_prereg.md) may take several nights, so a cell that was cut off by a stop is measured again.
In tiers J and K a cell that failed by itself is kept as failed, is never measured again, and counts as a miss in every score.
"""
import argparse
import json
import re
import shutil
from pathlib import Path

LIMIT_MIB = 400
OWN_MIB = 158_206  # What our server alone holds, the same in every undisturbed sweep.
MIN_SAMPLES = 40  # One every 5 s; a cell lasts at least 270 s.
SAME = ("tier", "gpu_uuid", "model", "max_num_seqs", "batch_tokens", "warmup_s", "measurement_s")


def own_processes(run):
    """Process IDs that vLLM wrote into this run's own server logs. Nothing else is taken from the logs."""
    return {pid for log in (run / "server").rglob("*.log") for pid in re.findall(r"\bpid=(\d+)\)", log.read_text(encoding="utf-8", errors="replace"))}


def process(app):
    return app.split(",")[1].strip()


def read(run):
    manifest = json.loads((run / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    samples = [json.loads(line) for line in (run / "gpu_samples.jsonl").read_text(encoding="utf-8").splitlines()]
    return manifest, samples


def cut_off(cell):
    """The run was stopped from outside during this cell. "running": it was killed and could not write that down."""
    return cell["status"] == "running" or cell["status"] == "incomplete" and cell.get("reason") == "interrupted"


def failed(manifest, key):
    """A cell of tier J or K that failed by itself."""
    cell = manifest["cells"][key]
    return manifest["settings"]["tier"] in ("J", "K") and cell["status"] not in ("complete", "pending") and not cut_off(cell)


def of_cell(manifest, samples, key):
    """The GPU samples of a cell. In a failed cell, less memory than our server holds is our server going down, not a visitor."""
    start = next(row["memory_mib"] for row in samples if row["cell"] is None)
    return [row for row in samples if row["cell"] == key
            and not (failed(manifest, key) and row["memory_mib"] < start + OWN_MIB - LIMIT_MIB)]


def disturbed(manifest, samples, own):
    """Cell key -> why it does not count, for every cell that was started."""
    start = next(row["memory_mib"] for row in samples if row["cell"] is None)
    order, reasons = list(manifest["cells"]), {}
    for key in order:
        rows = of_cell(manifest, samples, key)
        memory = [row["memory_mib"] for row in rows]
        strangers = {process(app) for row in rows for app in row["compute_apps"]} - own
        if memory and (max(memory) - min(memory) > LIMIT_MIB or any(abs(m - start - OWN_MIB) > LIMIT_MIB for m in memory)):
            reasons[key] = f"memory {min(memory)} to {max(memory)} MiB"
        elif strangers:
            reasons[key] = f"GPU process {', '.join(sorted(strangers))} is not our server"
        elif memory and len(memory) < MIN_SAMPLES and not failed(manifest, key):
            reasons[key] = f"only {len(memory)} GPU samples"
    for look in manifest.get("others_computed", []):  # Seen just before this cell, so the cell before it is in doubt too.
        at = order.index(look["cell"])
        for key in order[max(0, at - 1):at + 1]:
            reasons.setdefault(key, f"someone computed at {look['ts']}")
    return reasons


def choose(runs):
    """({cell key: run that counts}, missing keys, {(run, cell key): reason}). The first undisturbed measurement counts."""
    loaded = sorted(((run, *read(run)) for run in map(Path, runs)), key=lambda item: item[1]["started_at"])
    chosen, wanted, rejected = {}, {}, {}
    first = loaded[0][1]
    for run, manifest, samples in loaded:
        if any(manifest["settings"][k] != first["settings"][k] for k in SAME) or manifest.get("kv_cache_tokens") != first["kv_cache_tokens"]:
            raise ValueError(f"{run} ran another server or tier")
        bad = disturbed(manifest, samples, own_processes(run))
        rejected.update({(run, key): why for key, why in bad.items()})
        for key, cell in manifest["cells"].items():
            wanted[key] = None
            if key in chosen or key in bad or cell["status"] == "pending":
                continue
            tier = manifest["settings"]["tier"]
            if tier in ("I", "J", "K") and cut_off(cell):
                rejected[run, key] = "the run was stopped during it"
                continue
            if cell["status"] != "complete" and not failed(manifest, key):  # Dropping it would be a choice by result.
                raise ValueError(f"{run}: undisturbed cell {key} is {cell['status']}: nothing is scored")
            chosen[key] = run
    return chosen, [key for key in wanted if key not in chosen], rejected


def combine(runs, out):
    chosen, missing, rejected = choose(runs)
    if missing:
        raise ValueError(f"still missing: {missing}")
    loaded = {run: read(run) for run in set(chosen.values())}
    base, samples = loaded[chosen[next(iter(chosen))]]
    start = next(row for row in samples if row["cell"] is None)
    out.mkdir(parents=True)
    cells = {}
    for key, run in chosen.items():
        shutil.copytree(run / "cells" / key, out / "cells" / key)
        cells[key] = {**loaded[run][0]["cells"][key], "measured_in": run.name}
    # Each run started beside its own amount of foreign memory, so the samples are put on the level of the first run.
    # Each run also had its own server process. choose() has checked that every process in these cells was that server.
    with (out / "gpu_samples.jsonl").open("w", encoding="utf-8") as file:
        file.write(json.dumps(start) + "\n")
        for key, run in chosen.items():
            own_start = next(row["memory_mib"] for row in loaded[run][1] if row["cell"] is None)
            for row in of_cell(*loaded[run], key):
                file.write(json.dumps({**row, "memory_mib": row["memory_mib"] - own_start + start["memory_mib"],
                                       "compute_apps": ["GPU, our server" for _ in row["compute_apps"]]}) + "\n")
    manifest = {"schema_version": 1, "status": "COMPLETE", "rule": "docs/evidence/cell_rule_amendment.md", "settings": base["settings"],
                "started_at": base["started_at"], "kv_cache_tokens": base["kv_cache_tokens"], "cells": cells,
                "commits": {run.name: loaded[run][0]["settings"]["commit"] for run in loaded},
                "not_counted": [{"run": run.name, "cell": key, "why": why} for (run, key), why in rejected.items()]}
    (out / "f1_grid_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        chosen, missing, rejected = choose(args.runs)
        for (run, key), why in rejected.items():
            print(f"does not count: {run.name} {key}: {why}")
        print(f"{len(chosen)} cells count, {len(missing)} missing: {' '.join(missing)}")
        if args.out:
            combine(args.runs, args.out)
            print(f"wrote {args.out}")
    except (OSError, ValueError, KeyError, StopIteration) as error:
        raise SystemExit(f"STOP: {error!r}")
    return 3 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
