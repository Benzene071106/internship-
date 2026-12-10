"""Load native or loadtest observations and compare them to seeded simulation."""
import csv
from dataclasses import dataclass
import json
import math
from pathlib import Path
from statistics import mean, median

from bench.gateway_results import MIN_P95_REQUESTS
from twinloop.drift import absolute_percentage_error
from twinloop.interfaces import CurveModel, Shape
from twinloop.openloop import Prefill, simulate


METRICS = ("req_per_s", "out_tok_per_s", "ttft_p95_s")


@dataclass(frozen=True)
class Observation:
    source: str
    shape: Shape | None
    rate: float | None
    duration: float | None
    metrics: dict
    regime: str
    split: str
    reason: str | None = None


def number(row, key):
    try:
        value = float(row.get(key))
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def load_observations(path: Path, *, shape: Shape | None = None, rate: float | None = None,
                      regime: str = "other", split: str = "in_dist") -> list[Observation]:
    """Read loadtest points CSV or vllm bench serve JSON, with adjacent workload.json when present."""
    if regime not in ("other", "knee") or split not in ("in_dist", "ood"):
        raise ValueError("regime and split must be labelled")
    native = path.suffix.lower() == ".json"
    workload = {}
    if native:
        rows = [json.loads(path.read_text(encoding="utf-8"))]
        companion = path.with_name("workload.json")
        if companion.is_file():
            workload = json.loads(companion.read_text(encoding="utf-8"))
    else:
        with path.open(encoding="utf-8", newline="") as file:
            rows = list(csv.DictReader(file))

    observations = []
    for row in rows:
        flags = workload.get("command", [])
        def option(flag):
            if flag in flags:
                index = flags.index(flag) + 1
                return flags[index] if index < len(flags) else None
            return None

        def length(field, flag):
            value = number(row, field)
            if value is None:
                value = number({"value": option(flag)}, "value")
            return int(value) if value is not None and value > 0 and value.is_integer() else None

        input_len = length("prompt_len", "--random-input-len")
        output_len = length("max_tokens", "--random-output-len")
        observed_shape = (input_len, output_len) if input_len and output_len else shape
        shape_conflict = shape is not None and all(v is not None for v in (input_len, output_len)) and observed_shape != shape

        if native:
            observed_rate = number(workload, "rate") or number(row, "request_rate")
            duration = number(row, "duration")
            ttft_ms = number(row, "p95_ttft_ms")
            ttft = ttft_ms / 1000 if ttft_ms is not None else None
            count = number(row, "completed")
            req = number(row, "request_throughput")
            tokens = number(row, "output_throughput")
        else:
            observed_rate = number(row, "arrival_rate_req_per_s")
            duration = number(row, "window_s")
            ttft = number(row, "ttft_p95_s_client")
            count = number(row, "ttft_samples_client")
            req = number(row, "req_per_s")
            tokens = number(row, "out_tok_per_s_client")

        reason = row.get("invalid_reason") or None
        if shape_conflict or (rate is not None and observed_rate is not None and observed_rate != rate):
            reason = "workload conflicts with supplied shape or rate"
        elif row.get("load_mode") == "closed-loop" or (native and "inf" in (
                str(row.get("request_rate")).lower(), str(option("--request-rate")).lower())):
            reason = "closed-loop input"
        elif str(row.get("valid")).lower() == "false" or str(row.get("drained")).lower() == "false":
            reason = reason or "invalid or undrained point"
        elif native and (number(row, "failed") or 0) > 0:
            reason = reason or "native benchmark contains failed requests"
        if count is None or count < MIN_P95_REQUESTS:
            ttft = None
        observations.append(Observation(
            str(path), observed_shape, observed_rate if observed_rate is not None else rate, duration,
            dict(req_per_s=req, out_tok_per_s=tokens, ttft_p95_s=ttft), regime, split, reason))
    return observations


def quantile(values, fraction):
    values = sorted(values)
    index = fraction * (len(values) - 1)
    low, high = math.floor(index), math.ceil(index)
    return values[low] + (index - low) * (values[high] - values[low])


def validate(model: CurveModel, observations: list[Observation], *, seed: int = 7,
             prefill: Prefill | None = None) -> dict:
    seeds = tuple(range(seed, seed + 20))
    rows, skipped = [], []
    for observed in observations:
        if (observed.reason or not observed.shape or observed.rate is None or observed.rate <= 0
                or observed.duration is None or observed.duration <= 0):
            skipped.append({"source": observed.source, "rate": observed.rate,
                            "reason": observed.reason or "missing shape, rate or duration"})
            continue
        simulated = [simulate(model, observed.shape, observed.rate, observed.duration, current, prefill=prefill)
                     for current in seeds]
        metrics = {}
        for key in METRICS:
            values = [getattr(run, key) for run in simulated
                      if key != "ttft_p95_s" or run.arrivals >= MIN_P95_REQUESTS]
            values = [value for value in values if value is not None]
            actual = observed.metrics.get(key)
            if len(values) != len(seeds) or actual is None:
                metrics[key] = {"observed": actual, "reason": "missing metric or low n"}
                continue
            predicted = median(values)
            low, high = quantile(values, 0.10), quantile(values, 0.90)
            metrics[key] = dict(observed=actual, predicted=predicted, ape=absolute_percentage_error(predicted, actual),
                                p10=low, p90=high, covered=low <= actual <= high, width=high - low)
        rows.append({"source": observed.source, "shape": observed.shape, "rate": observed.rate,
                     "duration_s": observed.duration, "regime": observed.regime, "split": observed.split,
                     "metrics": metrics})

    aggregate = {}
    for split in ("in_dist", "ood"):
        aggregate[split] = {}
        for key in METRICS:
            selected = [(row["regime"], row["metrics"][key]) for row in rows
                        if row["split"] == split and "covered" in row["metrics"][key]]
            errors = [metric["ape"] for _, metric in selected if metric["ape"] is not None]
            knee = [metric["ape"] for regime, metric in selected if regime == "knee" and metric["ape"] is not None]
            aggregate[split][key] = dict(
                median_ape=median(errors) if errors else None, knee_ape=median(knee) if knee else None,
                coverage=mean(metric["covered"] for _, metric in selected) if selected else None,
                sharpness=mean(metric["width"] for _, metric in selected) if selected else None,
                samples=len(selected))
    return dict(load_mode="open-loop", seeds=seeds, rows=rows, aggregate=aggregate, skipped=skipped)
