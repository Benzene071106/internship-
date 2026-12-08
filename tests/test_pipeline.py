import math

import numpy as np
import pytest

from twinpipe.contracts import (
    CurveFit,
    Match,
    Mechanism,
    Policy,
    RequestOutcome,
    Rule,
    ShapeCurves,
    SweepPoint,
    TrafficMeta,
    TrafficRequest,
)
from twinpipe.curves import MechanismModel, _knee, fit_mechanism, isotonic_increasing
from twinpipe.outcomes import SLOs, summarize
from twinpipe.policy import NO_RULE, PolicyGate, _in_window, baseline_policy
from twinpipe.simulator import simulate
from twinpipe.traffic import synthesize
from twinpipe.client import parse_prometheus, pick


# --------------------------------------------------------------------------- helpers
def req(i, ts=0.0, tenant="A", workload="w", p=100, m=10):
    return TrafficRequest(req_id=f"r{i}", ts=ts, tenant=tenant, workload=workload, prompt_tokens=p, max_tokens=m)


class W:
    def __init__(self, r):
        self.req, self.arrival_t = r, r.ts


def flat_mechanism(ttft=0.1, itl=0.01, spread=1.0001):
    conc = [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0]
    curves = {
        "ttft_p50_s": CurveFit(metric="ttft_p50_s", concurrency=conc, values=[ttft] * 7),
        "ttft_p95_s": CurveFit(metric="ttft_p95_s", concurrency=conc, values=[ttft * spread] * 7),
        "itl_p50_s": CurveFit(metric="itl_p50_s", concurrency=conc, values=[itl] * 7),
        "itl_p95_s": CurveFit(metric="itl_p95_s", concurrency=conc, values=[itl * spread] * 7),
    }
    sc = ShapeCurves(shape="s", prompt_tokens=100, max_tokens=10, curves=curves, max_measured_concurrency=64)
    return Mechanism(mechanism_id="m-test", created_at="now", shapes=[sc], fit_error_mape=0.0)


# --------------------------------------------------------------------------- policy
def test_windows_including_overnight():
    assert _in_window("09:00-17:00", 10 * 3600)
    assert not _in_window("09:00-17:00", 18 * 3600)
    assert _in_window("23:00-07:00", 23.5 * 3600)
    assert _in_window("23:00-07:00", 2 * 3600)
    assert not _in_window("23:00-07:00", 12 * 3600)


def test_gate_priority_and_caps():
    pol = Policy(name="p", rules=[
        Rule(match=Match(tenant="T"), priority=10),
        Rule(match=Match(tenant="B"), priority=1, max_inflight=2),
    ])
    gate = PolicyGate(pol)
    waiting = [W(req(i, ts=i * 0.1, tenant="B")) for i in range(5)] + [W(req(9, ts=1.0, tenant="T"))]
    chosen = gate.select(waiting, 2.0, {}, 0)
    tenants = [w.req.tenant for w, _ in chosen]
    assert tenants[0] == "T"                     # higher priority first even though it arrived last
    assert tenants.count("B") == 2               # capped at 2


def test_cap_does_not_block_other_rules():
    pol = Policy(name="p", rules=[Rule(match=Match(tenant="B"), max_inflight=1, priority=10)])
    gate = PolicyGate(pol)
    waiting = [W(req(1, tenant="B")), W(req(2, tenant="B")), W(req(3, tenant="C"))]
    chosen = gate.select(waiting, 0.0, {0: 1}, 1)  # B already at its cap
    assert [w.req.tenant for w, _ in chosen] == ["C"]


def test_window_turns_rule_off():
    pol = Policy(name="p", rules=[Rule(match=Match(tenant="B"), max_inflight=1, windows=["09:00-17:00"])])
    gate = PolicyGate(pol, start_clock="16:59")
    assert gate.rule_index(req(1, tenant="B"), 0.0) == 0
    assert gate.rule_index(req(1, tenant="B"), 120.0) == NO_RULE


def test_global_cap():
    pol = Policy(name="p", global_max_inflight=3)
    chosen = PolicyGate(pol).select([W(req(i)) for i in range(10)], 0.0, {}, 1)
    assert len(chosen) == 2


# --------------------------------------------------------------------------- curves
def test_isotonic():
    assert isotonic_increasing([1, 3, 2, 4]) == [1, 2.5, 2.5, 4]
    assert isotonic_increasing([1, 2, 3]) == [1, 2, 3]


def _points(shape="chat", p=200):
    pts = []
    for c in [1, 2, 4, 8, 16, 32, 64, 128]:
        ttft = 0.05 * c if c <= 16 else 0.05 * 16 + 0.2 * (c - 16)
        thr = 50 * min(c, 32)
        pts.append(SweepPoint(shape=shape, prompt_tokens=p, max_tokens=64, concurrency=c, n_requests=50,
                              error_rate=0.0, ttft_p50_s=ttft, ttft_p95_s=ttft * 1.3, itl_p50_s=0.01 + 0.0005 * c,
                              itl_p95_s=(0.01 + 0.0005 * c) * 1.2, e2e_p50_s=1.0, throughput_tok_s=thr,
                              requests_s=thr / 64))
    return pts


def test_fit_is_monotone_and_has_error_and_knee():
    mech = fit_mechanism(_points())
    sc = mech.shapes[0]
    vals = sc.curves["ttft_p50_s"].values
    assert all(b >= a for a, b in zip(vals, vals[1:]))
    assert sc.curves["ttft_p50_s"].loo_mape is not None
    assert sc.knee_concurrency in (16, 32)
    model = MechanismModel(mech)
    assert model.predict("ttft_p50_s", 3, 200).value == pytest.approx(0.15, rel=0.15)
    assert model.predict("ttft_p50_s", 500, 200).extrapolated


def test_knee_from_throughput_plateau():
    assert _knee([1, 2, 4, 8], [0.1, 0.1, 0.5, 2.0], [10, 20, 21, 21]) == 2


def test_blend_between_shapes():
    mech = fit_mechanism(_points("short", 100) + [p.model_copy(update={
        "shape": "long", "prompt_tokens": 1000, "ttft_p50_s": p.ttft_p50_s * 4}) for p in _points()])
    model = MechanismModel(mech)
    lo = model.predict("ttft_p50_s", 4, 100).value
    hi = model.predict("ttft_p50_s", 4, 1000).value
    mid = model.predict("ttft_p50_s", 4, math.sqrt(100 * 1000)).value
    assert lo < mid < hi


# --------------------------------------------------------------------------- simulator
def test_single_request_timing_matches_curves():
    mech = flat_mechanism(ttft=0.2, itl=0.01)
    meta = TrafficMeta(name="t", duration_s=1, source="synthetic", n_requests=1)
    res = simulate(mech, meta, [req(0, m=11)], baseline_policy(), SLOs(), runs=1, dt=0.001)
    g = res.groups[0]
    # 0.2 s to first token, then 10 more tokens at 10 ms
    assert g.ttft_p50_s == pytest.approx(0.2, abs=0.01)
    assert g.finish_t_s == pytest.approx(0.3, abs=0.02)


def test_cap_serialises_work_and_everything_finishes():
    mech = flat_mechanism(ttft=0.1, itl=0.01)
    reqs = [req(i, ts=0.0, tenant="B", m=11) for i in range(6)]
    meta = TrafficMeta(name="t", duration_s=1, source="synthetic", n_requests=6)
    pol = Policy(name="cap1", rules=[Rule(match=Match(tenant="B"), max_inflight=1)])
    res = simulate(mech, meta, reqs, pol, SLOs(), runs=1, dt=0.001)
    g = res.groups[0]
    assert g.ok_rate == 1.0
    assert g.finish_t_s == pytest.approx(6 * 0.2, rel=0.05)   # one at a time, 0.2 s each


# --------------------------------------------------------------------------- traffic & outcomes
def test_synthesize_counts_and_order():
    meta, reqs = synthesize({
        "name": "x", "duration_s": 10, "seed": 1,
        "streams": [
            {"tenant": "A", "workload": "w", "kind": "poisson", "rate_rps": 5,
             "prompt_tokens": {"dist": "fixed", "value": 10}, "max_tokens": {"dist": "fixed", "value": 5}},
            {"tenant": "B", "workload": "b", "kind": "burst", "start_s": 2, "count": 20, "rate_rps": 10,
             "prompt_tokens": {"dist": "fixed", "value": 10}, "max_tokens": {"dist": "fixed", "value": 5}},
        ]})
    assert meta.n_requests == len(reqs)
    assert sum(r.tenant == "B" for r in reqs) == 20
    assert 25 <= sum(r.tenant == "A" for r in reqs) <= 80
    assert all(a.ts <= b.ts for a, b in zip(reqs, reqs[1:]))


def test_slo_breach_minutes():
    outs = [RequestOutcome(req_id=str(i), tenant="A", workload="w", arrival_t=i, admit_t=i,
                           first_token_t=i + (5.0 if i < 10 else 0.1), done_t=i + 6) for i in range(20)]
    g = summarize(outs, SLOs(window_s=10, targets={"A/w": 1.0}))[0]
    assert g.slo_breach_minutes == pytest.approx(10 / 60)


def test_prometheus_parsing_with_aliases():
    text = '# HELP x\nvllm:num_requests_running{model_name="m"} 3\nvllm:gpu_cache_usage_perc{a="b"} 0.5\n'
    m = parse_prometheus(text)
    assert pick(m, "running") == 3
    assert pick(m, "kv_usage") == 0.5
    assert pick(m, "waiting") is None
