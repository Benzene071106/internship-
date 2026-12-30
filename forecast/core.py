"""Forecast a first-token (TTFT) breach from the state of the server.

F4 v1 and v2 looked at latency and at traffic. Latency stays flat until the KV cache is full, so they saw nothing. The
cache itself fills over about a minute. This version reads the cache every few seconds and warns when it is on course
to be full within a minute. Everything here works on arrays, so the same code scores a simulation, a GPU replay
and a live server.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

TICK_S = 5.0
WINDOW_S = 60.0        # latency is judged over the last minute
MIN_REQUESTS = 20      # fewer requests than this in a minute cannot breach
SLOW_SHARE = 0.05      # p95 above the target means more than 5% of requests are slow
QUIET_TICKS = 60       # five minutes without a breach before the next one counts as new
ON, OFF = 1.0, 0.7     # alarm when the cache is on course to be full within a minute; stop when it is clearly not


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


def projected_kv(series: Series) -> np.ndarray:
    """Share of the KV cache in use one minute from now if it keeps filling as in the last 30 s. Above 1: it will be full.

    On development data a regression on seven signals, and one that also knew the size of every arriving request, were
    no better than this line (docs/f4_v3.md).
    """
    kv = _held(series.kv)
    return kv + 2 * _rise(kv, 30)


def eta_s(series: Series) -> np.ndarray:
    """Seconds until the KV cache is full if it keeps filling as in the last 30 s. Infinite when it is not filling."""
    kv = _held(series.kv)
    speed = _rise(kv, 30) / 30
    with np.errstate(divide="ignore", invalid="ignore"):
        eta = np.where(speed > 1e-6, (1 - kv) / speed, np.inf)
    return np.where(kv >= 1, 0.0, eta)


def breach(at: np.ndarray, arrival: np.ndarray, ttft: np.ndarray, target: float) -> np.ndarray:
    """Was TTFT p95 above `target` for the requests that arrived in the minute before each time in `at` (evenly spaced)?"""
    order = np.argsort(arrival, kind="stable")
    arrival, slow = arrival[order], ~(ttft[order] <= target)  # NaN: never answered, so slow
    total = np.r_[0, np.cumsum(slow)]
    end, start = np.searchsorted(arrival, at, "right"), np.searchsorted(arrival, at - WINDOW_S, "right")
    count = end - start
    over = total[end] - total[start] > SLOW_SHARE * count
    answered = np.sort(np.where(np.isfinite(ttft[order]), arrival + ttft[order], np.inf))
    late = np.searchsorted(arrival, at - target, "right") > np.searchsorted(answered, at, "right")
    over |= late & (count < MIN_REQUESTS)
    # With few arrivals a breach cannot start, but one that is under way goes on while those few are slow or still wait.
    fresh = np.diff(total[end], prepend=0) > 0  # and it starts with a slow request, not with fast ones leaving the window
    settled = np.maximum.accumulate(np.where((count >= MIN_REQUESTS) & over & fresh | ~over, np.arange(len(at)), -1))
    return over & (settled >= 0) & over[settled]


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
        leads.append(float((onset - early[0]) * TICK_S) if len(early) else None)
    known = [lead for lead in leads if lead is not None]
    return {"onsets": len(breaches), "warned": len(known), "recall": len(known) / len(breaches) if len(breaches) else None,
            "false_alarms": len(starts) - right, "precision": right / len(starts) if len(starts) else None,
            "lead_s": leads, "median_lead_s": float(np.median(known)) if known else None,
            "days": len(slow) * TICK_S / 86400}


def roc_auc(risk: np.ndarray, event: np.ndarray) -> float:
    """Chance that a tick before a breach has a higher risk than one that is not. Ties count half."""
    _, rank, count = np.unique(risk, return_inverse=True, return_counts=True)
    middle = np.cumsum(count) - (count - 1) / 2
    yes = int(event.sum())
    no = len(event) - yes
    return float((middle[rank][event].sum() - yes * (yes + 1) / 2) / (yes * no)) if yes and no else float("nan")


def alarm(risk: np.ndarray, on: float = ON, off: float = OFF) -> np.ndarray:
    """On after two ticks in a row above `on`; off again below `off`."""
    state, out = False, np.zeros(len(risk), bool)
    for i, value in enumerate(risk):
        state = value >= off if state else bool(i and value >= on and risk[i - 1] >= on)
        out[i] = state
    return out


class Watcher:
    """The same rule for a live server: give it each new reading of the KV cache."""
    LOOK_BACK_S = 30.0  # too strict for readings that come a little late: forecast/v5.py has the repair

    def __init__(self):
        self.readings: list[tuple[float, float]] = []
        self.above = self.warning = False

    def observe(self, now: float, kv: float | None) -> dict | None:
        """None without a reading. A failed scrape or a gap of over 30 s starts the history again."""
        if kv is None or not np.isfinite(kv):
            self.__init__()
            return None
        if self.readings and not 0 < now - self.readings[-1][0] <= 30:
            self.__init__()
        self.readings = [(t, value) for t, value in self.readings if now - t <= self.LOOK_BACK_S] + [(now, kv)]
        start, first = self.readings[0]
        # The first half minute has less history. The rise so far counts as the rise of 30 s, so it warns late, not early.
        rise = kv - first
        ahead = kv + 2 * rise
        self.warning = ahead >= OFF if self.warning else self.above and ahead >= ON
        self.above = ahead >= ON
        eta = max(0.0, (1 - kv) * (now - start) / rise) if rise > 1e-6 else 0.0 if kv >= 1 else None
        return {"kv": kv, "kv_in_60s": ahead, "eta_s": eta, "warning": self.warning}
