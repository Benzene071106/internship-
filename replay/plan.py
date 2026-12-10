"""Trace selection and offline replay sizing."""
from collections import Counter
import csv
import math
from typing import NamedTuple

from twinpipe.burstgpt import BurstGPTRow, load


class Arrival(NamedTuple):
    index: int
    scheduled_s: float
    row: BurstGPTRow


def select(path, config, part, start, end, compression):
    lower, upper = config[part]
    if not lower <= start < end or (upper is not None and end > upper):
        raise ValueError(f"window must be inside {part}; select --part heldout explicitly for held-out traffic")
    if not math.isfinite(compression) or compression <= 0:
        raise ValueError("compression must be finite and positive")
    duration = (end - start) / compression
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("compressed duration must be finite and positive")
    rows, _ = load(path, config, part=part)
    arrivals = [Arrival(i, (row.timestamp - start) / compression, row)
                for i, row in enumerate(rows) if start <= row.timestamp < end]
    arrivals.sort(key=lambda item: item.scheduled_s)
    return arrivals, duration


def percentile(values, q):
    return sorted(values)[math.ceil(q * len(values)) - 1] if values else None


def read_capacity(path):
    rates = {}
    with path.open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            reason = (row.get("invalid_reason") or "").strip().lower()
            mode = (row.get("load_mode") or "closed-loop").strip().lower()
            if (row.get("valid", "true").strip().lower() != "true"
                    or row.get("beyond_kv_capacity", "").strip().lower() == "true"
                    or reason not in ("", "nan") or mode != "closed-loop"):
                continue
            prompt = float(row.get("prompt_len") or row.get("prompt_tokens") or 0)
            output = float(row.get("max_tokens") or 0)
            rate = float(row.get("req_per_s") or row.get("requests_s") or 0)
            if all(math.isfinite(x) and x > 0 for x in (prompt, output, rate)):
                shape = (prompt, output)
                rates[shape] = max(rates.get(shape, 0), rate)
    if not rates:
        raise ValueError("Capacity CSV has no valid, positive closed-loop request rates")
    return rates


def describe(arrivals, duration, capacity=None):
    # Include quiet minutes. Scale the last partial minute by its actual duration.
    sizes = [min(60.0, duration - i * 60.0) for i in range(math.ceil(duration / 60))]
    counts = [0] * len(sizes)
    demand = [0.0] * len(sizes)
    group_counts = Counter()
    tokens_in = tokens_out = 0
    nearest = {}
    for arrival in arrivals:
        row = arrival.row
        minute = min(int(arrival.scheduled_s // 60), len(sizes) - 1)
        counts[minute] += 1
        group_counts[row.group] += 1
        tokens_in += row.request_tokens
        tokens_out += row.response_tokens
        if capacity:
            shape = (max(row.request_tokens, 1), max(row.response_tokens, 1))
            if shape not in nearest:
                # Compare relative length differences so prompt and output are comparable.
                nearest[shape] = min(sorted(capacity), key=lambda measured:
                                     sum(math.log(a / b) ** 2 for a, b in zip(shape, measured)))
            demand[minute] += 1 / capacity[nearest[shape]]
    rates = [count * 60 / size for count, size in zip(counts, sizes)]
    print(f"Fit plan: {len(arrivals):,} requests over {duration:.3f} real seconds ({len(sizes):,} minute buckets)")
    print(f"Requests per real minute: mean={len(arrivals) * 60 / duration:.2f}, "
          f"p95={percentile(rates, 0.95):.2f}, max={max(rates):.2f}")
    print(f"Tokens/s: in={tokens_in / duration:.2f}, out={tokens_out / duration:.2f}")
    for group, count in sorted(group_counts.items()):
        print(f"  {group}: {count:,} ({count / len(arrivals):.2%})")
    if capacity:
        loads = [seconds / size for seconds, size in zip(demand, sizes)]
        above_80 = sum(x > 0.8 for x in loads) / len(loads)
        above_100 = sum(x > 1.0 for x in loads) / len(loads)
        print(f"Minutes above closed-loop capacity: >80% {above_80:.2%}, >100% {above_100:.2%}")
