"""Build an offline shape-by-concurrency map of the historical B200 sweep."""
from argparse import ArgumentParser
from bisect import bisect_right
from collections import defaultdict
import csv
from io import StringIO
import json
from math import isfinite
from pathlib import Path
import subprocess

import numpy as np

from b200.loadtest import knee_hint
from twinpipe.outcomes import SLOs
from twinpipe.measurements import excluded


SHAPES = ((256, 64), (256, 512), (2048, 64), (2048, 512))
SUSPECT = {(2048, 64, 256), (2048, 64, 384)}
ROOT = Path(__file__).resolve().parents[1]


def read_published(ref):
    commit = subprocess.check_output(["git", "rev-parse", "--verify", f"{ref}^{{commit}}"],
                                     cwd=ROOT, encoding="utf-8").strip()
    sweeps = {}
    for prompt, output in SHAPES:
        path = f"results/sweep/points_p{prompt}_o{output}.csv"
        content = subprocess.check_output(["git", "show", f"{commit}:{path}"], cwd=ROOT, encoding="utf-8")
        sweeps[prompt, output] = [row for row in csv.DictReader(StringIO(content)) if not excluded(row)]
    return sweeps, {"kind": "historical_shared_gpu", "commit": commit}


def value(row, key):
    try:
        parsed = float(row[key])
    except (KeyError, TypeError, ValueError):
        return None
    return parsed if isfinite(parsed) and parsed > 0 else None


def build_grid(sweeps, targets, source):
    shapes, hotspots = [], []
    levels = sorted({int(row["concurrency"]) for rows in sweeps.values() for row in rows})
    for shape, rows in sorted(sweeps.items()):
        by_level = {int(row["concurrency"]): row for row in rows}
        if len(by_level) != len(rows):
            raise ValueError(f"Repeated level for shape {shape}")
        caps = {cap for row in rows if (cap := value(row, "kv_capacity_seqs")) is not None}
        if len(caps) > 1:
            raise ValueError(f"Different KV capacities for shape {shape}")
        cap = next(iter(caps), None)
        cells = []
        for level in levels:
            row = by_level.get(level)
            ttft = value(row, "ttft_p95_s_client") if row else None
            throughput = value(row, "out_tok_per_s_server") if row else None
            if (*shape, level) in SUSPECT and row:
                status, reason = "excluded", "historical shared-GPU suspect point"
            elif row is None:
                status, reason = "missing", "no measurement"
            elif row.get("valid", "").lower() != "true" or row.get("invalid_reason") or ttft is None or throughput is None:
                status, reason = "invalid", row.get("invalid_reason") or "missing or invalid measurement"
            else:
                status, reason = "measured", None
            measured = status == "measured"
            cells.append({"concurrency": level, "status": status, "reason": reason,
                          "ttft_p95_s": ttft if measured else None, "throughput_tok_s": throughput if measured else None,
                          "beyond_kv_capacity": level > cap if cap is not None else None})
            groups = [group for group, threshold in sorted(targets.items()) if measured and ttft > threshold]
            if groups:
                hotspots.append({"shape": list(shape), "concurrency": level, "ttft_p95_s": ttft,
                                 "violated_groups": groups})
        knee = knee_hint([
            {"valid": True, "stream": True, "concurrency": cell["concurrency"],
             "beyond_kv_capacity": cell["beyond_kv_capacity"], "ttft_p95_s_client": cell["ttft_p95_s"],
             "out_tok_per_s_server": cell["throughput_tok_s"], "out_tok_per_s_client": cell["throughput_tok_s"]}
            for cell in cells if cell["status"] == "measured"
        ])
        shapes.append({"shape": list(shape), "kv_capacity_seqs": cap, "knee_between": list(knee) if knee else None,
                       "cells": cells})
    return {"schema_version": "1", "sweep_source": source, "concurrency": levels, "ttft_slo_s": targets,
            "shapes": shapes, "hotspots": hotspots, "replay_window": None}


def replay_window(rows, start, duration, source):
    if not isfinite(start) or not isfinite(duration) or duration <= 0:
        raise ValueError("Window start and a positive duration must be finite")
    counts = defaultdict(int)
    latencies = defaultdict(list)
    for row in rows:
        if str(row.get("probe", "0")) != "0" or not start <= float(row["ts_start"]) < start + duration:
            continue
        group = row["group"]
        counts[group] += 1
        ttft = value(row, "ttft_s")
        if row.get("status") == "ok" and ttft is not None:
            latencies[group].append(ttft)
    total = sum(counts.values())
    return {"source": source, "start_unix_s": start, "duration_s": duration, "requests": total,
            "groups": {group: {"requests": n, "req_s": n / duration, "share": n / total,
                               "ttft_p95_s": float(np.percentile(latencies[group], 95)) if latencies[group] else None,
                               "ttft_samples": len(latencies[group])}
                       for group, n in sorted(counts.items())}}


def draw(report, path):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    shapes, levels = report["shapes"], report["concurrency"]
    figure = Figure(figsize=(max(11, len(levels) * 1.6), max(4.6, len(shapes) * 0.85 + 1.8)),
                    layout="constrained")
    FigureCanvasAgg(figure)
    axes = figure.subplots(1, 2)
    for ax, key, title in zip(axes, ("ttft_p95_s", "throughput_tok_s"), ("Client TTFT p95 (s)", "Throughput (tok/s)")):
        grid = np.array([[float("nan") if cell[key] is None else cell[key] for cell in row["cells"]] for row in shapes])
        if np.isfinite(grid).any():
            colors = ax.imshow(grid, cmap="cividis", aspect="auto")
            figure.colorbar(colors, ax=ax, fraction=0.045)
        else:
            ax.set(xlim=(-0.5, len(levels) - 0.5), ylim=(len(shapes) - 0.5, -0.5))
        ax.set(xticks=range(len(levels)), xticklabels=levels, xlabel="Concurrent requests", title=title,
               yticks=range(len(shapes)), yticklabels=[f"{a}:{b}" for a, b in (row["shape"] for row in shapes)])
        for y, row in enumerate(shapes):
            for x, cell in enumerate(row["cells"]):
                if cell["status"] == "excluded":
                    ax.text(x, y, "EX", color="#a41c26", ha="center", va="center", fontsize=8)
            if row["kv_capacity_seqs"]:
                boundary = bisect_right(levels, row["kv_capacity_seqs"])
                if 0 < boundary < len(levels):
                    ax.vlines(boundary - 0.5, y - 0.5, y + 0.5, color="#db6247", linewidth=2)
            if row["knee_between"]:
                x = levels.index(row["knee_between"][1])
                ax.scatter(x, y, marker="D", facecolors="none", edgecolors="white", s=70, linewidths=1.5)
    figure.suptitle("Historical shared-GPU sweep   |   EX = excluded   |   Diamond = knee   |   Red line = KV wall")
    figure.savefig(path, dpi=160)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="origin/results", help="local Git ref containing published sweep data")
    parser.add_argument("--out", type=Path, default=Path("out/spatial"))
    parser.add_argument("--slos", type=Path, default=Path("configs/slos.yaml"))
    parser.add_argument("--replay-log", type=Path)
    parser.add_argument("--window-start", type=float)
    parser.add_argument("--window-s", type=float)
    parser.add_argument("--replay-source", choices=("replay", "synthetic"))
    args = parser.parse_args()
    sweeps, source = read_published(args.ref)
    report = build_grid(sweeps, SLOs.load(args.slos).targets, source)
    if args.replay_log is not None:
        if None in (args.window_start, args.window_s, args.replay_source):
            parser.error("--replay-log requires --window-start, --window-s and --replay-source")
        with args.replay_log.open(encoding="utf-8") as file:
            report["replay_window"] = replay_window(map(json.loads, file), args.window_start,
                                                    args.window_s, args.replay_source)
    args.out.mkdir(parents=True, exist_ok=True)
    draw(report, args.out / "heatmap.png")
    (args.out / "spatial.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
