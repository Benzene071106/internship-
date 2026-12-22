"""Replay public BurstGPT traffic on the simulated vLLM server and record what a monitoring scrape would have seen.

The latencies are SIMULATED. They show whether the method can work, not that it works on the DGX.
"""
from __future__ import annotations

from array import array
from dataclasses import dataclass

import numpy as np

from forecast import core

DAY_S = 86400


def traffic(rows, days: tuple[float, float], speed: float, seed: int) -> list[tuple[float, int, int, str]]:
    """(arrival, prompt, output, group) of the requests of those days, `speed` times faster than recorded."""
    start, end = (day * DAY_S for day in days)
    rows = [row for row in rows if start <= row.timestamp < end]
    # The trace has whole seconds. Spread the requests inside their second.
    at = (np.array([row.timestamp for row in rows]) - start + np.random.default_rng(seed).random(len(rows))) / speed
    return [(float(at[i]), max(1, rows[i].request_tokens), max(1, rows[i].response_tokens), rows[i].group)
            for i in np.argsort(at, kind="stable")]


@dataclass(frozen=True)
class World:
    series: core.Series
    arrival: np.ndarray
    ttft: np.ndarray

    def breach(self, target: float) -> np.ndarray:
        return core.breach(self.series.t, self.arrival, self.ttft, target)


def rolling_p95(at: np.ndarray, first_token: np.ndarray, ttft: np.ndarray) -> np.ndarray:
    """TTFT p95 of the first tokens sent in the minute before each time."""
    order = np.argsort(first_token)
    first_token, ttft = first_token[order], ttft[order]
    end, start = np.searchsorted(first_token, at, "right"), np.searchsorted(first_token, at - core.WINDOW_S, "right")
    return np.array([np.quantile(ttft[a:b], 0.95) if b > a else np.nan for a, b in zip(start, end)])


class _Steps:
    """Takes the simulator's step records and keeps them compact: weeks of traffic make millions."""

    def __init__(self):
        self.values = array("d")

    def append(self, step) -> None:
        self.values.extend(step)

    def table(self) -> np.ndarray:
        return np.frombuffer(self.values).reshape(-1, 7)


def run(requests, engine=None) -> World:
    from enginesim.core import Engine, Request, Trace, simulate

    engine, trace = engine or Engine(), Trace(_Steps())
    results = simulate([Request(*request) for request in requests], engine, trace=trace)
    arrival = np.array([r.request.arrival for r in results])
    first = np.array([r.first_token for r in results])
    steps = trace.steps.table()
    t = np.arange(1, int(max(r.finish for r in results) / core.TICK_S) + 2) * core.TICK_S
    step = np.searchsorted(steps[:, 0], t, "right") - 1
    busy = (step >= 0) & (t <= steps[step, 0] + steps[step, 1])
    kv, running, waiting = (np.where(busy, steps[step, column], 0.0) for column in (6, 4, 5))
    series = core.Series(t, kv / (engine.kv_tokens // engine.block), running, waiting,
                         np.searchsorted(np.sort(arrival), t, "right").astype(float),
                         rolling_p95(t, first, first - arrival))
    return World(series, arrival, first - arrival)
