"""Fit response curves (the GPU node's mechanism) from sweep points, and query them.

Method, kept simple and auditable:

1. For each shape and metric, force the points to be non-decreasing in
   concurrency (isotonic regression): more load never makes latency better,
   so dips are treated as measurement noise.
2. Interpolate in log-log space with a monotone cubic (PCHIP). Latency curves
   are close to straight lines on log-log axes until the knee, then bend up.
3. Beyond the largest measured concurrency, extend the last segment's slope and
   flag the prediction as *extrapolated*.
4. Report leave-one-out error: drop each interior point, refit, predict it.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
from scipy.interpolate import PchipInterpolator

from .contracts import CurveFit, Mechanism, ShapeCurves, SweepPoint
from .measurements import excluded, excluded_path

FIT_METRICS = ("ttft_p50_s", "ttft_p95_s", "itl_p50_s", "itl_p95_s")


# --------------------------------------------------------------------------- #
# Fitting helpers
# --------------------------------------------------------------------------- #
def isotonic_increasing(y: list[float]) -> list[float]:
    """Pool-adjacent-violators: closest non-decreasing sequence (equal weights)."""
    blocks: list[list[float]] = []  # [sum, count]
    for v in y:
        blocks.append([v, 1])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            s, n = blocks.pop()
            blocks[-1][0] += s
            blocks[-1][1] += n
    out: list[float] = []
    for s, n in blocks:
        out.extend([s / n] * n)
    return out


class _Curve:
    """Monotone log-log interpolator with linear extrapolation on both ends."""

    def __init__(self, conc: list[float], values: list[float]):
        order = np.argsort(conc)
        c = np.asarray(conc, dtype=float)[order]
        v = np.asarray(values, dtype=float)[order]
        v = np.maximum(v, 1e-6)
        self.x = np.log(c)
        self.y = np.log(v)
        self.c_max = float(c[-1])
        self.c_min = float(c[0])
        self._f = PchipInterpolator(self.x, self.y, extrapolate=False) if len(c) >= 2 else None

    def __call__(self, conc: float) -> float:
        conc = max(conc, 1.0)
        x = math.log(conc)
        if self._f is None:
            return float(math.exp(self.y[0]))
        if x <= self.x[0]:
            return float(math.exp(self.y[0]))
        if x >= self.x[-1]:
            slope = (self.y[-1] - self.y[-2]) / max(1e-9, self.x[-1] - self.x[-2])
            slope = max(slope, 0.0)
            return float(math.exp(self.y[-1] + slope * (x - self.x[-1])))
        return float(math.exp(self._f(x)))


def _loo_mape(conc: list[float], vals: list[float]) -> Optional[float]:
    if len(conc) < 4:
        return None
    errs = []
    for i in range(1, len(conc) - 1):
        c_tr = conc[:i] + conc[i + 1:]
        v_tr = vals[:i] + vals[i + 1:]
        pred = _Curve(c_tr, v_tr)(conc[i])
        if vals[i] > 0:
            errs.append(abs(pred - vals[i]) / vals[i])
    return float(np.mean(errs)) if errs else None


def _knee(conc: list[int], ttft95: list[float], thr: list[float], factor: float = 3.0) -> Optional[int]:
    """Last concurrency before throughput stops paying for the extra latency."""
    for i in range(1, len(conc)):
        gain = thr[i] / thr[i - 1] - 1 if thr[i - 1] > 0 else 0.0
        slow = ttft95[i] / ttft95[i - 1] if ttft95[i - 1] > 0 else 1.0
        if gain < 0.10 and slow > 1.3:
            return conc[i - 1]
    base = ttft95[0]
    for c, t in zip(conc, ttft95):
        if t >= factor * base:
            return c
    return None


def fit_mechanism(points: list[SweepPoint], labels: Optional[dict[str, str]] = None) -> Mechanism:
    df = pd.DataFrame([p.model_dump() for p in points if p.beyond_kv_capacity is not True])
    if not df.empty:
        df = df[df["error_rate"] <= 0.5].dropna(subset=["ttft_p50_s", "itl_p50_s"])
    if df.empty:
        raise ValueError("no usable sweep points (all failed or empty)")

    shapes: list[ShapeCurves] = []
    all_errs: list[float] = []
    notes: list[str] = []
    for name, g in df.groupby("shape", sort=False):
        g = g.sort_values("concurrency")
        conc = g["concurrency"].astype(float).tolist()
        curves: dict[str, CurveFit] = {}
        for metric in FIT_METRICS:
            raw = g[metric].astype(float).tolist()
            mono = isotonic_increasing(raw)
            err = _loo_mape(conc, mono)
            curves[metric] = CurveFit(metric=metric, concurrency=conc, values=mono, loo_mape=err)
            if err is not None and metric in ("ttft_p50_s", "itl_p50_s"):
                all_errs.append(err)
        knee = _knee([int(c) for c in conc], g["ttft_p95_s"].tolist(), g["throughput_tok_s"].tolist())
        shapes.append(ShapeCurves(
            shape=str(name),
            prompt_tokens=float(g["prompt_tokens"].mean()),
            max_tokens=int(g["max_tokens"].iloc[0]),
            curves=curves,
            knee_concurrency=knee,
            max_measured_concurrency=int(max(conc)),
        ))
        if len(conc) < 4:
            notes.append(f"shape {name}: fewer than 4 levels, held-out error not computed")

    shapes.sort(key=lambda s: s.prompt_tokens)
    fit_err = float(np.mean(all_errs)) if all_errs else 0.15
    if not all_errs:
        notes.append("no held-out error available; using 15% as a cautious default")
    payload = json.dumps([s.model_dump() for s in shapes], sort_keys=True).encode()
    mech_id = "mech-" + hashlib.sha1(payload).hexdigest()[:10]
    return Mechanism(
        mechanism_id=mech_id,
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        labels=labels or {},
        shapes=shapes,
        fit_error_mape=fit_err,
        notes=notes,
    )


# --------------------------------------------------------------------------- #
# Querying a fitted mechanism
# --------------------------------------------------------------------------- #
@dataclass
class Prediction:
    value: float
    extrapolated: bool


class MechanismModel:
    """Answers: at concurrency c, for a prompt of p tokens, what TTFT/ITL to expect?

    Between measured prompt lengths it blends the two nearest shapes in log space.
    """

    def __init__(self, mech: Mechanism):
        self.mech = mech
        self.shapes = sorted(mech.shapes, key=lambda s: s.prompt_tokens)
        self._curves = [
            {m: _Curve(cf.concurrency, cf.values) for m, cf in s.curves.items()} for s in self.shapes
        ]
        self.c_max = min(s.max_measured_concurrency for s in self.shapes)

    @classmethod
    def load(cls, path: Path) -> "MechanismModel":
        return cls(Mechanism.model_validate_json(Path(path).read_text()))

    def predict(self, metric: str, concurrency: float, prompt_tokens: float) -> Prediction:
        extrap = concurrency > self.c_max
        ps = [s.prompt_tokens for s in self.shapes]
        if len(ps) == 1 or prompt_tokens <= ps[0]:
            return Prediction(self._curves[0][metric](concurrency), extrap)
        if prompt_tokens >= ps[-1]:
            return Prediction(self._curves[-1][metric](concurrency), extrap)
        j = int(np.searchsorted(ps, prompt_tokens))
        lo, hi = j - 1, j
        w = (math.log(prompt_tokens) - math.log(ps[lo])) / (math.log(ps[hi]) - math.log(ps[lo]))
        a = self._curves[lo][metric](concurrency)
        b = self._curves[hi][metric](concurrency)
        return Prediction(float(math.exp((1 - w) * math.log(a) + w * math.log(b))), extrap)

    def spread(self, base: str, concurrency: float, prompt_tokens: float) -> float:
        """Log-normal sigma implied by the p50/p95 pair, so simulated tails look real."""
        p50 = self.predict(f"{base}_p50_s", concurrency, prompt_tokens).value
        p95 = self.predict(f"{base}_p95_s", concurrency, prompt_tokens).value
        if p50 <= 0 or p95 <= p50:
            return 0.02
        return float(min(1.0, max(0.02, math.log(p95 / p50) / 1.645)))


def load_points(path: Path) -> list[SweepPoint]:
    if excluded_path(path):
        return []
    df = pd.read_csv(path, dtype={"schema_version": str, "shape": str, "measurements_valid": str})
    df = df.astype(object).where(pd.notna(df), None)
    return [SweepPoint(**row) for row in df.to_dict(orient="records") if not excluded(row)]
