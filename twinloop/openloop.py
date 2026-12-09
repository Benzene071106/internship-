"""Seeded, single-shape Poisson traffic over a processor-sharing curve."""
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
import math
import random
from statistics import mean
from typing import Callable

from .interfaces import CurveModel, Shape


Prefill = Callable[[Shape, int], float]


@dataclass(frozen=True)
class Simulation:
    seed: int
    arrivals: int
    completions: int
    max_inflight: int
    req_per_s: float
    out_tok_per_s: float
    ttft_p95_s: float | None
    mean_queue_wait_s: float | None


def poisson_arrivals(rate, duration, seed):
    generator = random.Random(seed)
    timestamp = generator.expovariate(rate)
    while timestamp < duration:
        yield timestamp
        timestamp += generator.expovariate(rate)


def simulate(model: CurveModel, shape: Shape, rate: float, duration: float, seed: int,
             *, warmup: float = 0, prefill: Prefill | None = None) -> Simulation:
    """Measure arrivals and completions in [warmup, duration); drain the arrival cohort."""
    if not all(math.isfinite(v) for v in (rate, duration, warmup)) or rate <= 0 or not 0 <= warmup < duration:
        raise ValueError("Require finite positive rate and 0 <= warmup < duration")
    if len(shape) != 2 or any(type(length) is not int or length < 1 for length in shape):
        raise ValueError("shape must have positive integer input and output lengths")
    capacity = model.kv_capacity(shape)
    if not math.isfinite(capacity) or capacity < 1:
        raise ValueError("Curve must have finite KV capacity of at least one request")
    cap = math.floor(capacity)

    @lru_cache(maxsize=None)
    def prediction(inflight):
        return model.predict(shape, inflight)

    @lru_cache(maxsize=None)
    def per_request_rate(inflight):
        aggregate = prediction(inflight)["out_tok_per_s"]
        if not math.isfinite(aggregate) or aggregate <= 0:
            raise ValueError(f"Curve must supply positive finite throughput at concurrency {inflight}")
        return aggregate / inflight

    @lru_cache(maxsize=None)
    def prefill_at(inflight):
        if prefill is None:
            point = prediction(inflight)
            seconds = point["ttft_p95_s"] - point["queue_time_s"]
        else:
            seconds = prefill(shape, inflight)
        if not math.isfinite(seconds) or (prefill is not None and seconds < 0):
            raise ValueError("Prefill duration must be finite and nonnegative")
        return max(0.0, seconds)

    pending, active = deque(), deque()
    arrivals = iter(poisson_arrivals(rate, duration, seed))
    next_arrival = next(arrivals, math.inf)
    # All requests require equal service. A virtual service clock lets us update
    # remaining work for all active requests when the sharing rate changes.
    now = service = 0.0
    peak = completed = 0
    waits, ttfts = [], []
    tokens = shape[1]
    while next_arrival < math.inf or active:
        speed = per_request_rate(len(active)) if active else 0.0
        departure = now + max(0.0, active[0] - service) / speed if active else math.inf
        if next_arrival < departure:
            service += (next_arrival - now) * speed
            now = next_arrival
            pending.append(now)
            next_arrival = next(arrivals, math.inf)
        else:
            now = departure
            service = active.popleft()
            completed += warmup <= now < duration
        while pending and len(active) < cap:
            arrival = pending.popleft()
            active.append(service + tokens)
            if warmup <= arrival < duration:
                wait = now - arrival
                waits.append(wait)
                ttfts.append(wait + prefill_at(len(active)))
        peak = max(peak, len(active))

    count = len(ttfts)
    window = duration - warmup
    return Simulation(seed, count, completed, peak, completed / window, completed * tokens / window,
                      sorted(ttfts)[math.ceil(0.95 * count) - 1] if count else None,
                      mean(waits) if count else None)
