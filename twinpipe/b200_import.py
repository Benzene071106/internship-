"""Convert valid B200 CSV rows to the pipeline sweep format."""
import csv
import json
import math
from pathlib import Path

from .contracts import SweepPoint
from .measurements import excluded, excluded_path


def number(row, key):
    value = float(row.get(key) or "nan")
    return value if math.isfinite(value) else None


def import_points(paths: list[Path], out: Path, *, rehearsal: bool = False) -> tuple[int, int]:
    points = []
    skipped = 0
    model = None
    seen = set()
    for path in paths:
        if not rehearsal and excluded_path(path):
            continue
        with path.open(encoding="utf-8", newline="") as file:
            for line, row in enumerate(csv.DictReader(file), start=2):
                try:
                    if (not rehearsal and excluded(row)) or row["valid"].lower() != "true":
                        skipped += 1
                        continue
                    errors = int(row["errors"])
                    n = int(row["completed"]) + errors
                    stream = row.get("stream", "").lower() == "true"
                    suffix = "_client" if stream else ""
                    ttft_p50 = number(row, "ttft_p50_s" + suffix)
                    ttft_p95 = number(row, "ttft_p95_s" + suffix)
                    itl_p50 = number(row, "itl_p50_s" + suffix)
                    itl_p95 = number(row, "itl_p95_s" + suffix)
                    missing_client_latency = stream and None in (ttft_p50, itl_p50, itl_p95)
                    if not n or errors / n > 0.01 or ttft_p95 is None or missing_client_latency:
                        skipped += 1
                        continue
                    if model is not None and model != row["model"]:
                        raise ValueError("input includes more than one model")
                    model = row["model"]
                    prompt, output = int(row["prompt_len"]), int(row["max_tokens"])
                    shape = f"p{prompt}_o{output}"
                    concurrency = int(row["concurrency"])
                    key = (shape, concurrency)
                    if key in seen:
                        raise ValueError(f"duplicate shape and level: {shape}/{concurrency}")
                    seen.add(key)
                    throughput = number(row, "out_tok_per_s_server")
                    e2e = number(row, "e2e_p50_s_client" if stream else "e2e_p50_s_server")
                    capacity_flag = (row.get("beyond_kv_capacity") or "").lower()
                    itl_p50_source = "client_stream" if stream else "histogram"
                    if itl_p50 is None:
                        itl_p50 = number(row, "itl_mean_s")
                        itl_p50_source = "mean_fallback"
                    if itl_p50 is None:
                        raise ValueError("missing both ITL p50 and ITL mean")
                    points.append(SweepPoint(
                        shape=shape,
                        prompt_tokens=prompt,
                        max_tokens=output,
                        concurrency=concurrency,
                        n_requests=n,
                        error_rate=errors / n,
                        ttft_p50_s=ttft_p50,
                        ttft_p95_s=ttft_p95,
                        itl_p50_s=itl_p50,
                        itl_p50_source=itl_p50_source,
                        itl_p95_s=itl_p95,
                        e2e_p50_s=e2e if e2e is not None else number(row, "e2e_p50_s_client"),
                        throughput_tok_s=throughput if throughput is not None else number(row, "out_tok_per_s_client"),
                        requests_s=number(row, "req_per_s"),
                        kv_usage_mean=number(row, "kv_avg"),
                        kv_usage_max=number(row, "kv_max"),
                        waiting_mean=number(row, "waiting_avg"),
                        running_mean=number(row, "running_avg"),
                        kv_capacity_seqs=number(row, "kv_capacity_seqs"),
                        beyond_kv_capacity={"true": True, "false": False}.get(capacity_flag),
                        preemptions=number(row, "preemptions"),
                        gpu_util_mean=number(row, "gpu_util_avg"),
                        gpu_mem_used_gb_max=number(row, "gpu_mem_gb"),
                    ))
                except (KeyError, ValueError) as exc:
                    raise ValueError(f"{path}:{line}: {exc}") from exc

    if not points:
        raise ValueError(f"the input files contain no valid B200 points (skipped {skipped} rows)")
    out.mkdir(parents=True, exist_ok=True)
    with (out / "sweep_points.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(SweepPoint.model_fields))
        writer.writeheader()
        writer.writerows(point.model_dump() for point in points)
    (out / "sweep_config.json").write_text(
        json.dumps({"labels": {"source": "b200", "model": model}}, indent=2),
        encoding="utf-8",
    )
    return len(points), skipped
