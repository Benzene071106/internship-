"""Compare a prediction with a measurement of the same traffic and policy."""
from __future__ import annotations

import math
from typing import Optional

from pydantic import BaseModel

from .contracts import ScenarioResult

CHECK_METRICS = ("ttft_p50_s", "ttft_p95_s", "gateway_wait_p95_s", "e2e_p95_s", "finish_t_s",
                 "slo_breach_minutes")


class Check(BaseModel):
    group: str
    metric: str
    predicted: Optional[float]
    band_low: Optional[float]
    band_high: Optional[float]
    measured: Optional[float]
    abs_error: Optional[float]
    pct_error: Optional[float]
    within_band: Optional[bool]


class Validation(BaseModel):
    policy: str
    traffic: str
    mechanism_id: Optional[str]
    checks: list[Check]
    ttft_p95_mape: Optional[float]
    finish_mape: Optional[float]
    band_hit_rate: Optional[float]


def _ok(v: Optional[float]) -> bool:
    return v is not None and not (isinstance(v, float) and math.isnan(v))


def compare(pred: ScenarioResult, meas: ScenarioResult, tolerance_s: float = 0.05) -> Validation:
    """``tolerance_s`` widens bands slightly so sub-50ms differences don't count as misses."""
    p_by = {g.group: g for g in pred.groups}
    m_by = {g.group: g for g in meas.groups}
    checks: list[Check] = []
    for g in sorted(set(p_by) & set(m_by)):
        for metric in CHECK_METRICS:
            pv, mv = getattr(p_by[g], metric), getattr(m_by[g], metric)
            band = pred.bands.get(g, {}).get(metric)
            if not (_ok(pv) and _ok(mv)):
                continue
            abs_err = abs(pv - mv)
            # A % error on a near-zero value (e.g. 0.01 s vs 0.00 s wait) is noise, not signal.
            floor = 0.05 if metric.endswith("_s") else 0.05
            pct = abs_err / mv if mv > floor else None
            within = None
            if band is not None:
                within = band.low - tolerance_s <= mv <= band.high + tolerance_s
            checks.append(Check(group=g, metric=metric, predicted=pv,
                                band_low=band.low if band else None, band_high=band.high if band else None,
                                measured=mv, abs_error=abs_err, pct_error=pct, within_band=within))

    def mape(metric: str) -> Optional[float]:
        errs = [c.pct_error for c in checks if c.metric == metric and c.pct_error is not None]
        return sum(errs) / len(errs) if errs else None

    hits = [c.within_band for c in checks if c.within_band is not None]
    return Validation(
        policy=pred.policy, traffic=pred.traffic, mechanism_id=pred.mechanism_id, checks=checks,
        ttft_p95_mape=mape("ttft_p95_s"), finish_mape=mape("finish_t_s"),
        band_hit_rate=(sum(hits) / len(hits)) if hits else None,
    )
