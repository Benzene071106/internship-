"""Shared benchmark summaries and acceptance criteria."""
import json
import math
from pathlib import Path
from statistics import median


MIN_P95_REQUESTS = 200


METRICS = {
    "ttft_p95_ms": "TTFT p95 ms",
    "itl_p50_ms": "ITL p50 ms",
    "itl_p95_ms": "ITL p95 ms",
    "e2e_p95_ms": "E2E p95 ms",
    "tokens_per_s": "Throughput tok/s",
    "gateway_cpu_pct": "Gateway CPU %",
    "gateway_rss_mib": "Gateway RSS MiB",
}
LIMITS = {
    "added_ttft_p95_ms": 5,
    "itl_p95_change_pct": 2,
    "e2e_p95_change_pct": 2,
    "throughput_change_pct": 2,
    "gateway_cpu_pct": 50,
    "ttft_gap_p95_ms": 5,
}


def percentile(values, quantile):
    if not values:
        return None
    return sorted(values)[math.ceil(len(values) * quantile) - 1]


def summarize(values):
    samples = [v for v in values if v is not None and math.isfinite(v)]
    if len(samples) != len(values):
        return dict(median=None, min=None, max=None)
    return dict(median=median(samples), min=min(samples), max=max(samples))


def difference(direct, gateway):
    return gateway - direct if direct is not None and gateway is not None else None


def criteria(direct, gateway, *, paired=False):
    def relative(key):
        base = direct.get(key)
        delta = difference(base, gateway.get(key))
        return abs(delta) / base * 100 if delta is not None and base > 0 else None

    measured = {
        "added_ttft_p95_ms": difference(direct.get("ttft_p95_ms"), gateway.get("ttft_p95_ms")),
        "itl_p95_change_pct": relative("itl_p95_ms"),
        "e2e_p95_change_pct": relative("e2e_p95_ms"),
        "throughput_change_pct": relative("tokens_per_s"),
        "gateway_cpu_pct": gateway.get("gateway_cpu_pct"),
    }
    strict = {"added_ttft_p95_ms", "gateway_cpu_pct"}
    if paired:
        measured["ttft_gap_p95_ms"] = gateway.get("ttft_gap_p95_ms")
    return {
        key: {
            "value": value, "limit": LIMITS[key], "operator": "<" if key in strict else "<=",
            "pass": value is not None and math.isfinite(value)
            and (value < LIMITS[key] if key in strict else value <= LIMITS[key]),
        }
        for key, value in measured.items()
    }


def result_row(level, mode, trials, *, paired=False):
    metrics = dict(METRICS)
    if paired:
        metrics.update(vllm_cpu_pct="vLLM CPU %", ttft_gap_p95_ms="Paired TTFT gap p95 ms")
    grouped = {}
    for key in metrics:
        direct = [trial["direct"].get(key) for trial in trials]
        gateway = [trial["gateway"].get(key) for trial in trials]
        grouped[key] = {
            "direct": summarize(direct),
            "gateway": summarize(gateway),
            "delta": summarize([difference(a, b) for a, b in zip(direct, gateway)]),
        }
    representative = {path: {key: values[path]["median"] for key, values in grouped.items()}
                      for path in ("direct", "gateway")}
    checks = criteria(**representative, paired=paired)
    if paired:
        checks["valid_samples"] = {
            "pass": all(trial[path].get("valid", False) for trial in trials for path in ("direct", "gateway"))
        }
    return {"level": level, "mode": mode, "metrics": grouped, "criteria": checks,
            "pass": all(check["pass"] for check in checks.values()), "trials": trials}


def show_table(rows):
    def cell(stats):
        value = stats["median"]
        return "n/a" if value is None else f"{value:.2f} [{stats['min']:.2f}, {stats['max']:.2f}]"

    print("| Mode | Streams | Metric | Direct | Gateway | Delta |")
    print("|---|---:|---|---:|---:|---:|")
    for row in rows:
        for key, paths in row["metrics"].items():
            values = " | ".join(cell(paths[path]) for path in ("direct", "gateway", "delta"))
            print(f"| {row['mode']} | {row['level']} | {METRICS.get(key, key)} | {values} |")
    print("\n| Mode | Streams | Result | Failed criteria |")
    print("|---|---:|---|---|")
    for row in rows:
        failures = ", ".join(key for key, check in row["criteria"].items() if not check["pass"])
        print(f"| {row['mode']} | {row['level']} | {'PASS' if row['pass'] else 'FAIL'} | {failures or 'none'} |")


def save_results(path, metadata, workload, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    report = {"schema_version": "1", "metadata": metadata, "workload": workload,
              "limits": LIMITS, "rows": rows, "pass": all(row["pass"] for row in rows)}
    path.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return report
