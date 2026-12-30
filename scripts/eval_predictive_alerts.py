"""Replay the repository's predict_linear rules on a dashboard range export."""
import argparse
from bisect import bisect_right
from collections import defaultdict
import csv
from dataclasses import dataclass
import json
from math import isfinite
from operator import gt, lt
from pathlib import Path
import re
from statistics import linear_regression

import yaml

ROOT = Path(__file__).resolve().parents[1]
METRIC = r"[A-Za-z_:][\w:]*"
SELECTOR = rf"({METRIC})(?:\{{([^}}]+)\}})?"
COMPARISONS = {"<": lt, ">": gt}


def seconds(value):
    unit = {"s": 1, "m": 60, "h": 3600}
    return int(value[:-1]) * unit[value[-1]]


@dataclass(frozen=True)
class Rule:
    name: str
    metric: str
    excluded: tuple
    denominator: str | None
    guard: str
    limit: float
    window: int
    horizon: int
    direction: str
    threshold: float
    hold: int
    ceiling: float = float("inf")  # above it the metric itself is wrong


def load_rules(path):
    rules = []
    for group in yaml.safe_load(path.read_text(encoding="utf-8"))["groups"]:
        for row in group["rules"]:
            expr = " ".join(row["expr"].split())
            if "predict_linear(" not in expr:
                continue
            pattern = (rf"\({SELECTOR}(?: / {SELECTOR})? ([<>]) ([\d.]+)(?: <= ([\d.]+))?\) and "
                       rf"predict_linear\({SELECTOR}\[(\d+[smh])\], ([\d *]+)\) ([<>]) ([\d.]+)")
            match = re.fullmatch(pattern, expr)
            if not match:
                raise ValueError(f"unsupported predict_linear rule: {row['alert']}")
            metric, selector, divisor, divisor_selector, op, limit, ceiling, target, target_selector, window, horizon, direction, threshold = match.groups()
            exclusions = re.fullmatch(r'fstype!~"([^"]+)"', selector) if selector else None
            if metric != target or selector != target_selector or (divisor and selector != divisor_selector) or (selector and not exclusions):
                raise ValueError(f"unsupported label matching in {row['alert']}")
            factors = horizon.split("*")
            duration = 1
            for factor in factors:
                duration *= int(factor)
            rules.append(Rule(row["alert"], metric, tuple(exclusions[1].split("|")) if exclusions else (),
                              divisor, op, float(limit), seconds(window), duration,
                              direction, float(threshold), seconds(row["for"]), float(ceiling or "inf")))
    return rules


def read_series(path):
    data, steps = defaultdict(dict), set()
    with path.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            steps.add(int(row["step_s"]))
            labels = tuple(sorted(json.loads(row["labels"]).items()))
            ts, value = float(row["timestamp"]), float(row["value"])
            if isfinite(ts) and isfinite(value):
                data[row["metric"], labels][ts] = value
    if len(steps) != 1 or min(steps) <= 0 or not data:
        raise ValueError("CSV must contain finite samples with one positive step")
    return data, steps.pop()


def future_outcome(times, values, start, horizon, step, direction, threshold):
    compare = COMPARISONS[direction]
    finish = start + horizon
    span = times[bisect_right(times, start):bisect_right(times, finish)]
    if any(compare(values[ts], threshold) or values[ts] == threshold for ts in span):
        return "confirmed"
    if times[-1] < finish or any(b - a > step for a, b in zip([start, *span], [*span, finish])):
        return "unknown"
    return "false_alarm"


def replay(data, step, rules):
    fired, coverage = [], {}
    for rule in rules:
        eligible = 0
        for (metric, labels), values in data.items():
            if metric != rule.metric or dict(labels).get("fstype") in rule.excluded:
                continue
            divisor = data.get((rule.denominator, labels), {}) if rule.denominator else None
            times = sorted(values)
            pending, previous, active = None, None, False
            for index, ts in enumerate(times):
                if previous is not None and ts - previous > step:
                    pending, active = None, False
                previous = ts
                window = times[bisect_right(times, ts - rule.window):index + 1]
                denom = 1 if divisor is None else divisor.get(ts)
                # Start after a full input window; a missing denominator is inconclusive.
                if ts - times[0] < rule.window or len(window) < 2 or denom is None or denom <= 0:
                    pending, active = None, False
                    continue
                eligible += step
                slope, intercept = linear_regression([t - ts for t in window], [values[t] for t in window])
                breach = (COMPARISONS[rule.guard](values[ts] / denom, rule.limit)
                          and values[ts] / denom <= rule.ceiling
                          and COMPARISONS[rule.direction](intercept + slope * rule.horizon, rule.threshold))
                if not breach:
                    pending, active = None, False
                    continue
                pending = ts if pending is None else pending
                if not active and ts - pending >= rule.hold:
                    fired.append(dict(rule=rule.name, labels=dict(labels), timestamp=ts,
                                      outcome=future_outcome(times, values, ts, rule.horizon, step,
                                                             rule.direction, rule.threshold)))
                    active = True
        coverage[rule.name] = eligible / 3600
    all_times = [ts for values in data.values() for ts in values]
    return dict(label="MODELED", hours_covered=(max(all_times) - min(all_times)) / 3600,
                eligible_series_hours=coverage, fired=fired,
                false_alarms=sum(row["outcome"] == "false_alarm" for row in fired),
                unknown_outcomes=sum(row["outcome"] == "unknown" for row in fired))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path", type=Path)
    parser.add_argument("--rules", type=Path, default=ROOT / "monitoring/rules/predictive.yml")
    args = parser.parse_args()
    print(json.dumps(replay(*read_series(args.csv_path), load_rules(args.rules)), indent=2))


if __name__ == "__main__":
    main()
