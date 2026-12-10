"""Compute SLO-qualified request throughput from a measurement-window CSV."""
import argparse
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
BURSTGPT_GROUPS = {f"{model}-{kind}" for model in ("ChatGPT", "GPT-4")
                   for kind in ("API log", "Conversation log")}


def number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def thresholds(path: Path) -> dict[str, tuple[float, float]]:
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    result = {}
    for group, limits in config["targets"].items():
        if group not in BURSTGPT_GROUPS:
            continue
        ttft = number(limits.get("ttft_p95_s", limits.get("ttft_s")))
        itl = number(limits.get("itl_p95_s", limits.get("itl_s")))
        if ttft is not None and itl is not None and ttft > 0 and itl > 0:
            result[group] = ttft, itl
    return result


def score(path: Path, targets: dict, duration: float, *, group: str | None = None,
          concurrency: int | None = None) -> dict:
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be finite and positive")
    if concurrency is not None and concurrency < 1:
        raise ValueError("concurrency must be positive")
    counts = defaultdict(Counter)
    levels = set()
    with path.open(encoding="utf-8", newline="") as file:
        rows = csv.DictReader(file)
        fields = set(rows.fieldnames or ())
        if not {"ok", "ttft_s", "itl_s"} <= fields:
            raise ValueError("expected ok, ttft_s, and itl_s request columns")
        if concurrency is not None and "concurrency" not in fields:
            raise ValueError("the CSV has no concurrency column")
        if not {"started_in_measurement_window", "started_s"} & fields:
            raise ValueError("request start times or start-in-window flags are required")
        for row in rows:
            if (row.get("probe") or "0").strip() == "1":
                continue
            level = row.get("concurrency")
            if concurrency is not None and number(level) != concurrency:
                continue
            if level:
                levels.add(level)
            in_window = row.get("started_in_measurement_window")
            if in_window is not None:
                if in_window.strip().lower() not in ("true", "1"):
                    continue
            else:
                started = number(row.get("started_s"))
                if started is None or not 0 <= started < duration:
                    continue
            tenant = (row.get("group") or group or "").strip()
            if not tenant:
                raise ValueError("provide --group for an unlabeled single-tenant CSV")
            counts[tenant]["requests"] += 1
            if tenant not in targets:
                continue
            if row["ok"].strip().lower() not in ("true", "1"):
                counts[tenant]["failed"] += 1
                continue
            observed = number(row["ttft_s"]), number(row["itl_s"])
            if any(value is None or value < 0 for value in observed):
                counts[tenant]["missing_latency"] += 1
                continue
            if all(value <= limit for value, limit in zip(observed, targets[tenant])):
                counts[tenant]["qualified"] += 1
    if len(levels) > 1:
        raise ValueError("CSV spans multiple measurement windows; select --concurrency")
    groups = {}
    for tenant, counter in sorted(counts.items()):
        groups[tenant] = {"requests": counter["requests"]}
        if tenant in targets:
            groups[tenant].update(qualified=counter["qualified"], failed=counter["failed"],
                                  missing_latency=counter["missing_latency"],
                                  goodput_req_per_s=counter["qualified"] / duration)
        else:
            groups[tenant].update(goodput_req_per_s=None, reason="SLOs not yet defined")
    covered = [item for item in groups.values() if item["goodput_req_per_s"] is not None]
    return {"window_s": duration, "groups": groups, "complete_slo_coverage": bool(groups) and len(covered) == len(groups),
            "covered_group_goodput_req_per_s": sum(item["goodput_req_per_s"] for item in covered) if covered else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=Path, required=True)
    parser.add_argument("--slos", type=Path, default=ROOT / "configs/slos.yaml")
    parser.add_argument("--duration-s", type=float, required=True)
    parser.add_argument("--concurrency", type=int)
    parser.add_argument("--group", help="group attribution for an unlabeled single-tenant CSV")
    args = parser.parse_args()
    try:
        targets = thresholds(args.slos)
        if not targets:
            print("SLOs not yet defined")
        else:
            report = score(args.requests, targets, args.duration_s, group=args.group, concurrency=args.concurrency)
            print(json.dumps(report, indent=2, allow_nan=False))
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
