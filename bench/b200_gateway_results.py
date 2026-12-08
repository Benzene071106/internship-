"""Process-group CPU accounting and reporting for the DGX gateway benchmark."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import platform
import subprocess
from time import perf_counter

from .gateway_results import percentile, result_row, save_results, show_table


LEVELS = (64, 256, 512)


def cpu_snapshot(gateway_pid, vllm_pid):
    groups = {gateway_pid: 0, vllm_pid: 0}
    leaders = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        group = int(fields[2])
        if group in groups:
            groups[group] += int(fields[11]) + int(fields[12])
            if int(entry.name) == group:
                leaders.add(group)
    if leaders != groups.keys():
        raise RuntimeError("Gateway or vLLM process group stopped during CPU accounting")
    hz = os.sysconf("SC_CLK_TCK")
    return {"t": perf_counter(), "gateway_cpu_s": groups[gateway_pid] / hz,
            "vllm_cpu_s": groups[vllm_pid] / hz}


def read_arm(out, level, path):
    with (out / f"{level}-{path}.csv").open(encoding="utf-8", newline="") as file:
        point, = csv.DictReader(file)

    def number(key, factor=1):
        value = float(point[key]) * factor
        return value if math.isfinite(value) else None

    return {
        "ttft_p95_ms": number("ttft_p95_s_client", 1000),
        "itl_p50_ms": number("itl_p50_s_client", 1000),
        "itl_p95_ms": number("itl_p95_s_client", 1000),
        "e2e_p95_ms": number("e2e_p95_s_client", 1000),
        "tokens_per_s": number("out_tok_per_s_client"),
        "gateway_cpu_pct": number("gateway_cpu_pct"), "vllm_cpu_pct": number("vllm_cpu_pct"),
        "valid": point["valid"] == "True", "invalid_reason": point["invalid_reason"],
    }


def paired_ttft(path, gateway_log):
    gaps = []
    selected = 0
    with path.open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            in_window = row.get("started_in_measurement_window", row["in_measurement_window"])
            if in_window != "True" or row["ok"] != "True":
                continue
            selected += 1
            trace = gateway_log.get(row["trace_id"])
            if trace is not None and trace["status"] == "ok" and trace["ttft_s"] is not None and row["ttft_s"]:
                gaps.append(abs(float(row["ttft_s"]) - trace["ttft_s"]) * 1000)
    return (percentile(gaps, 0.95) if len(gaps) == selected else None, len(gaps), selected)


def report(out, commit):
    with (out / "gateway_requests.jsonl").open(encoding="utf-8") as file:
        gateway_log = {entry["trace_id"]: entry for entry in map(json.loads, file)}
    rows = []
    for index, level in enumerate(LEVELS):
        direct, gateway = (read_arm(out, level, path) for path in ("direct", "gateway"))
        gap, matched, selected = paired_ttft(out / f"{level}-gateway_requests.csv", gateway_log)
        gateway.update(ttft_gap_p95_ms=gap, paired_requests=matched, selected_requests=selected)
        order = ["direct", "gateway"] if index % 2 == 0 else ["gateway", "direct"]
        rows.append(result_row(level, "stream=true", [{"order": order, "direct": direct, "gateway": gateway}],
                               paired=True))
    metadata = {"os": platform.platform(), "python": platform.python_version(),
                "git_commit": commit, "cpu_count": os.cpu_count()}
    workload = {"levels": LEVELS, "prompt_tokens": 256, "output_tokens": 64,
                "duration_s": 120, "warmup_s": 30, "ttft_pairing": "X-Trace-Id",
                "cpu_basis": "change in /proc process-group CPU seconds over each measurement window"}
    path = out / "acceptance.json"
    result = save_results(path, metadata, workload, rows)
    show_table(rows)
    print(f"\nResults JSON: {path}")
    return int(not result["pass"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("commit")
    args = parser.parse_args()
    raise SystemExit(report(args.out, args.commit))


if __name__ == "__main__":
    main()
