"""Forecast a first-token (TTFT) breach from the state of the server.

F4 v1 and v2 looked at latency and at traffic. Latency stays flat until the KV cache is full, so they saw nothing. The
cache itself fills over about a minute. This version reads the cache, the queue and the traffic every few seconds, and
turns them into one risk number. Everything here works on arrays, so the same code scores a simulation, a GPU replay
and a live server.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np

TICK_S = 5.0
WINDOW_S = 60.0        # latency is judged over the last minute
MIN_REQUESTS = 20      # fewer requests than this in a minute cannot breach
SLOW_SHARE = 0.05      # p95 above the target means more than 5% of requests are slow
QUIET_TICKS = 60       # five minutes without a breach before the next one counts as new
FEATURES = ("kv", "kv_rise_15s", "kv_rise_30s", "kv_rise_60s", "kv_in_60s", "running", "waiting", "waiting_rise_15s",
            "arrivals_15s", "arrivals_60s", "arrival_jump", "ttft")


@dataclass(frozen=True)
class Series:
    """One row per tick, holding only what a scrape at that moment can see."""
    t: np.ndarray
    kv: np.ndarray        # share of the KV cache in use, 0 to 1
    running: np.ndarray
    waiting: np.ndarray
    arrived: np.ndarray   # requests received so far (a counter)
    ttft_p95: np.ndarray  # of the first tokens sent in the last minute; NaN when there were none

    def tail(self, ticks: int) -> Series:
        return Series(*(value[-ticks:] for value in vars(self).values()))


def _held(values: np.ndarray) -> np.ndarray:
    """Repeat the last known value where a scrape failed; 0 before the first."""
    known = np.isfinite(values)
    last = np.maximum.accumulate(np.where(known, np.arange(len(values)), -1))
    return np.where(last >= 0, values[last], 0.0)


def _rise(values: np.ndarray, seconds: float) -> np.ndarray:
    back = np.maximum(np.arange(len(values)) - round(seconds / TICK_S), 0)
    return values - values[back]


def features(series: Series) -> np.ndarray:
    kv, waiting, arrived = _held(series.kv), _held(series.waiting), _held(series.arrived)
    rate_15, rate_60 = _rise(arrived, 15) / 15, _rise(arrived, 60) / 60
    return np.column_stack([
        kv, _rise(kv, 15), _rise(kv, 30), _rise(kv, 60), np.clip(kv + 2 * _rise(kv, 30), 0, 2),
        np.log1p(_held(series.running)), np.log1p(waiting), np.arcsinh(_rise(waiting, 15)),
        np.log1p(rate_15), np.log1p(rate_60), np.log1p(rate_15) - np.log1p(rate_60), np.log1p(_held(series.ttft_p95))])


def eta_s(series: Series) -> np.ndarray:
    """Seconds until the KV cache is full if it keeps filling as in the last 30 s. Infinite when it is not filling."""
    kv = _held(series.kv)
    speed = _rise(kv, 30) / 30
    with np.errstate(divide="ignore", invalid="ignore"):
        eta = np.where(speed > 1e-6, (1 - kv) / speed, np.inf)
    return np.where(kv >= 1, 0.0, eta)


def breach(at: np.ndarray, arrival: np.ndarray, ttft: np.ndarray, target: float) -> np.ndarray:
    """Was TTFT p95 above `target` for the requests that arrived in the minute before each time in `at`?"""
    order = np.argsort(arrival, kind="stable")
    arrival, slow = arrival[order], ~(ttft[order] <= target)  # NaN: never answered, so slow
    total = np.r_[0, np.cumsum(slow)]
    end, start = np.searchsorted(arrival, at, "right"), np.searchsorted(arrival, at - WINDOW_S, "right")
    count = end - start
    return (count >= MIN_REQUESTS) & (total[end] - total[start] > SLOW_SHARE * count)


def onsets(slow: np.ndarray) -> np.ndarray:
    ticks = np.flatnonzero(slow)
    return ticks[np.diff(ticks, prepend=-QUIET_TICKS - 1) > QUIET_TICKS]


def _calm(slow: np.ndarray) -> np.ndarray:
    """Ticks with no breach now or in the last five minutes: only there can a warning be new."""
    total = np.r_[0, np.cumsum(slow)]
    index = np.arange(len(slow))
    return total[index + 1] == total[np.maximum(index - QUIET_TICKS, 0)]


def labels(slow: np.ndarray, horizon_s: float) -> tuple[np.ndarray, np.ndarray]:
    """(ticks that can be scored, ticks after which a new breach starts within the horizon)"""
    event = np.zeros(len(slow), bool)
    for onset in onsets(slow):
        event[max(0, onset - round(horizon_s / TICK_S)):onset] = True
    calm = _calm(slow)
    return calm, event & calm


def score_events(alarms: np.ndarray, slow: np.ndarray, horizon_s: float) -> dict:
    """Count warnings the way an operator would. An alarm is right if a new breach starts within `horizon_s` of it."""
    calm, starts = _calm(slow), np.flatnonzero(alarms & ~np.r_[False, alarms[:-1]])
    starts = starts[calm[starts]]
    breaches, within = onsets(slow), round(horizon_s / TICK_S)
    leads, right = [], 0
    for onset in breaches:
        early = starts[(starts < onset) & (starts >= onset - within)]
        right += len(early)
        if len(early):
            leads.append(float((onset - early[0]) * TICK_S))
    return {"onsets": len(breaches), "warned": len(leads), "recall": len(leads) / len(breaches) if len(breaches) else None,
            "false_alarms": len(starts) - right, "precision": right / len(starts) if len(starts) else None,
            "lead_s": leads, "median_lead_s": float(np.median(leads)) if leads else None,
            "days": len(slow) * TICK_S / 86400}


def roc_auc(risk: np.ndarray, event: np.ndarray) -> float:
    """Chance that a tick before a breach has a higher risk than one that is not. Ties count half."""
    _, rank, count = np.unique(risk, return_inverse=True, return_counts=True)
    middle = np.cumsum(count) - (count - 1) / 2
    yes = int(event.sum())
    no = len(event) - yes
    return float((middle[rank][event].sum() - yes * (yes + 1) / 2) / (yes * no)) if yes and no else float("nan")


def alarm(risk: np.ndarray, on: float, off: float) -> np.ndarray:
    """On after two ticks in a row above `on`; off again below `off`."""
    state, out = False, np.zeros(len(risk), bool)
    for i, value in enumerate(risk):
        state = value >= off if state else bool(i and value >= on and risk[i - 1] >= on)
        out[i] = state
    return out


@dataclass(frozen=True)
class Model:
    """Logistic regression. `on` and `off` are the alarm thresholds that were frozen with it."""
    mean: np.ndarray
    scale: np.ndarray
    weights: np.ndarray  # the last one is the constant
    on: float = 0.5
    off: float = 0.25

    @classmethod
    def fit(cls, x: np.ndarray, event: np.ndarray, *, penalty: float = 1.0, rounds: int = 50) -> Model:
        mean, scale = x.mean(axis=0), np.maximum(x.std(axis=0), 1e-6)
        z = np.column_stack([(x - mean) / scale, np.ones(len(x))])
        # Breaches are rare. Both classes get the same total weight, so the risk is a score and not a frequency.
        share = np.where(event, 0.5 / max(event.sum(), 1), 0.5 / max((~event).sum(), 1)) * 1000
        ridge = np.diag(np.r_[np.full(x.shape[1], penalty), 1e-6])
        weights = np.zeros(z.shape[1])
        for _ in range(rounds):
            p = 1 / (1 + np.exp(-np.clip(z @ weights, -30, 30)))
            gradient = z.T @ (share * (event - p)) - ridge @ weights
            step = np.linalg.solve((z * (share * p * (1 - p))[:, None]).T @ z + ridge, gradient)
            weights = weights + step * min(1, 5 / max(np.abs(step).max(), 1e-12))
            if np.abs(step).max() < 1e-8:
                break
        return cls(mean, scale, weights)

    def risk(self, x: np.ndarray) -> np.ndarray:
        score = (x - self.mean) / self.scale @ self.weights[:-1] + self.weights[-1]
        return 1 / (1 + np.exp(-np.clip(score, -30, 30)))

    def save(self, path: Path) -> None:
        Path(path).write_text(json.dumps({
            "features": FEATURES, "mean": self.mean.tolist(), "scale": self.scale.tolist(),
            "weights": self.weights.tolist(), "on": self.on, "off": self.off}, indent=1) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> Model:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if tuple(data["features"]) != FEATURES:
            raise ValueError("the saved model was fitted on other features")
        return cls(np.array(data["mean"]), np.array(data["scale"]), np.array(data["weights"]), data["on"], data["off"])
