"""Process-group CPU accounting and reporting for the DGX gateway benchmark."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import platform
from statistics import mean, median
from time import perf_counter

from .gateway_results import LIMITS, MIN_P95_REQUESTS, percentile


RATES = (10, 20)
CONTROLS = {"aa": "A/A control", "delay10": "delay10 control", "none": "Normal acceptance"}
ARMS = ("direct_1", "gateway_1", "direct_2", "gateway_2")
WARMUP_SECONDS = 30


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
        value = float(point.get(key) or "nan") * factor
        return value if math.isfinite(value) else None

    return {
        "ttft_p95_ms": number("ttft_p95_s_client", 1000),
        "itl_p50_ms": number("itl_p50_s_client", 1000),
        "itl_p95_ms": number("itl_p95_s_client", 1000),
        "e2e_p95_ms": number("e2e_p95_s_client", 1000),
        "tokens_per_s": number("out_tok_per_s_client"),
        "ttft_samples": number("ttft_samples_client"), "itl_samples": number("itl_samples_client"),
        "e2e_samples": number("completed"),
        "gateway_cpu_pct": number("gateway_cpu_pct"), "vllm_cpu_pct": number("vllm_cpu_pct"),
        "cache_salt": point.get("cache_salt"),
        "prefix_cache_hit_peak_pct": number("prefix_cache_hit_peak_pct"),
        "valid": point["valid"] == "True" and point["drained"] == "True", "invalid_reason": point["invalid_reason"],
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


def overall(verdicts):
    verdicts = set(verdicts)
    return "FAIL" if "FAIL" in verdicts else "INCONCLUSIVE" if "INCONCLUSIVE" in verdicts else "PASS"


def metric_result(key, arms):
    samples = {arm: values.get(key) for arm, values in arms.items()}
    row = dict(samples, noise_pct=None, delta_pct=None, verdict="FAIL")
    g = [samples["gateway_1"], samples["gateway_2"]]
    if None in g:
        return row
    if key == "ttft_gap_p95_ms":
        if max(g) <= LIMITS[key]:
            row["verdict"] = "PASS"
        return row
    d = [samples["direct_1"], samples["direct_2"]]
    if None in d:
        return row
    baseline = mean(d)
    noise = abs(d[0] - d[1])
    delta = median(g) - baseline
    if baseline > 0:
        row.update(noise_pct=100 * noise / baseline, delta_pct=100 * delta / baseline)
    if key == "ttft_p95_ms":
        row["delta_ms"] = delta
        limit = LIMITS["added_ttft_p95_ms"]
        noisy, passed = noise > limit, delta < limit
    elif key == "gateway_cpu_pct":
        limit = LIMITS[key]
        noisy, passed = noise > limit, median(g) < limit
    else:
        if baseline <= 0:
            return row
        threshold = {"tokens_per_s": "throughput_change_pct", "itl_p95_ms": "itl_p95_change_pct",
                     "e2e_p95_ms": "e2e_p95_change_pct"}[key]
        limit = LIMITS[threshold]
        overhead = abs(row["delta_pct"])
        noisy, passed = row["noise_pct"] > limit, overhead <= limit
    row["verdict"] = "INCONCLUSIVE" if noisy else "PASS" if passed else "FAIL"
    return row


def rate_result(rate, directories, control):
    arms = {}
    for arm in ARMS:
        directory = directories[arm]
        values = read_arm(directory, rate, arm)
        if control != "aa" and arm.startswith("gateway"):
            with (directory / "gateway_requests.jsonl").open(encoding="utf-8") as file:
                logs = {row["trace_id"]: row for row in map(json.loads, file)}
            gap, matched, total = paired_ttft(directory / f"{rate}-{arm}_requests.csv", logs)
            values.update(ttft_gap_p95_ms=gap, paired_requests=matched, selected_requests=total)
        arms[arm] = values
    keys = ("ttft_p95_ms", "itl_p95_ms", "e2e_p95_ms", "tokens_per_s", "gateway_cpu_pct", "ttft_gap_p95_ms")
    if control == "aa":
        keys = keys[:-2]  # No proxy process or proxy-side trace exists in A/A.
    metrics = {key: metric_result(key, arms) for key in keys}
    for key, field in (("ttft_p95_ms", "ttft_samples"), ("itl_p95_ms", "itl_samples"),
                       ("e2e_p95_ms", "e2e_samples")):
        counts = {arm: values[field] for arm, values in arms.items()}
        if any(count is None or count < MIN_P95_REQUESTS for count in counts.values()):
            metrics[key] = dict.fromkeys(ARMS + ("delta_ms", "delta_pct", "noise_pct"))
            metrics[key].update(verdict="INCONCLUSIVE", reason="low n", counts=counts)
            for values in arms.values():
                values[key] = None
    if control != "aa":
        pairs = [arms[key] for key in ("gateway_1", "gateway_2")]
        if all(0 < arm["paired_requests"] == arm["selected_requests"] for arm in pairs):
            if any(arm["paired_requests"] < MIN_P95_REQUESTS for arm in pairs):
                metrics["ttft_gap_p95_ms"] = dict.fromkeys(ARMS + ("delta_pct", "noise_pct"))
                metrics["ttft_gap_p95_ms"].update(verdict="INCONCLUSIVE", reason="low n")
                for arm in pairs:
                    arm["ttft_gap_p95_ms"] = None
    valid = all(arm["valid"] for arm in arms.values())
    verdict = overall(row["verdict"] for row in metrics.values()) if valid else "FAIL"
    return dict(rate=rate, arms=arms, metrics=metrics, valid=valid, verdict=verdict)


def report(out, commit, directories, duration, control="none", *, controls_failed=False):
    rows = [rate_result(rate, arms, control) for rate, arms in directories.items()]
    verdict = overall(row["verdict"] for row in rows)
    result = dict(schema_version="2", git_commit=commit, os=platform.platform(), load_mode="open-loop", seed=7,
                  prompt_tokens=256, output_tokens=64, duration_s=duration, order=ARMS,
                  limits=LIMITS, rows=rows, verdict=verdict)
    result.update(control=control, label=CONTROLS[control])
    for rate, arms in directories.items():
        if "warmup" in arms:
            summary = arms["warmup"] / f"{rate}-warmup_summary.json"
            warmup_salt = json.loads(summary.read_text(encoding="utf-8")).get("cache_salt") if summary.is_file() else None
            result["warmup"] = {"warmup": True, "cache_salt": warmup_salt, "scored": False, "rate": rate, "duration_s": WARMUP_SECONDS,
                                "summary": Path(os.path.relpath(summary, out)).as_posix()}
    if controls_failed:
        result.update(raw_verdict=verdict, verdict="INCONCLUSIVE", reason="gateway controls failed")
        verdict = result["verdict"]
    if control == "delay10":
        result["expected_added_ttft_ms"] = 10
    with (out / "acceptance.json").open("x", encoding="utf-8") as file:
        json.dump(result, file, indent=2, allow_nan=False)
    columns = ("direct_1", "direct_2", "gateway_1", "gateway_2", "noise_pct", "delta_pct")
    lines = [CONTROLS[control], "", "| req/s | metric | direct_1 | direct_2 | gateway_1 | gateway_2 | noise % | delta % | verdict |",
             "|---:|---|---:|---:|---:|---:|---:|---:|---|"]
    summaries = []
    for row in rows:
        for key, metric in row["metrics"].items():
            cells = [f"{metric[c]:.3f}" if metric[c] is not None else "n/a" for c in columns]
            lines.append("| " + " | ".join([str(row["rate"]), key, *cells, metric.get("reason", metric["verdict"])]) + " |")
        summaries.append(f"{row['rate']} req/s: {row['verdict']} (valid arms: {row['valid']})")
        for arm, values in row["arms"].items():
            if not values["valid"]:
                summaries.append(f"{row['rate']} req/s {arm} INVALID: {values['invalid_reason'] or 'did not drain'}")
    lines.extend(["", *summaries])
    lines.append(f"Overall: {verdict}" + (" (gateway controls failed)" if controls_failed else ""))
    table = "\n".join(lines)
    with (out / "acceptance.md").open("x", encoding="utf-8") as file:
        print(table, file=file)
    print(table)
    return verdict


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("commit")
    parser.add_argument("--rates", nargs="+", type=int, default=RATES)
    parser.add_argument("--duration", type=int, default=120)
    parser.add_argument("--control", choices=CONTROLS, default="none")
    args = parser.parse_args()
    directories = {rate: dict.fromkeys(ARMS, args.out) for rate in args.rates}
    directories[args.rates[0]]["warmup"] = args.out
    raise SystemExit(report(args.out, args.commit, directories, args.duration, args.control) == "FAIL")


if __name__ == "__main__":
    main()
