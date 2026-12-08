"""Policy sandbox: replay recorded traffic through the gate and the fitted mechanism.

Model (deliberately simple, stated so it can be challenged):

* The server is a black box described by the sweep curves. ``c`` = number of
  requests in flight at the server (admitted by the gate, not yet finished),
  the same quantity the sweep controlled.
* When a request is admitted, its server-side TTFT is read from the TTFT curve
  at the current ``c`` and its prompt length.
* After the first token, it produces tokens at 1 / ITL(c) per second, where
  ``c`` is re-read every step, so a request slows down when load rises.
* Per-request noise is log-normal with the spread implied by the p50/p95 curves,
  so simulated tails look like measured tails.
* Each Monte Carlo run also scales all curves by a factor drawn from the fit's
  held-out error, so the band reflects how sure we are about the curves.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .contracts import (
    Band,
    Mechanism,
    Policy,
    RequestOutcome,
    ScenarioResult,
    TrafficMeta,
    TrafficRequest,
)
from .curves import MechanismModel
from .outcomes import SLOs, summarize
from .policy import PolicyGate


class _LookupTable:
    """Pre-computed curve values on a (concurrency x prompt-length bin) grid."""

    def __init__(self, model: MechanismModel, max_c: int, n_bins: int = 24):
        ps = [s.prompt_tokens for s in model.shapes]
        lo, hi = max(1.0, min(ps) / 4), max(ps) * 4
        self.edges = np.geomspace(lo, hi, n_bins + 1)
        centers = np.sqrt(self.edges[:-1] * self.edges[1:])
        self.max_c = max_c
        shape = (max_c + 1, n_bins)
        self.ttft = np.zeros(shape)
        self.itl = np.zeros(shape)
        self.ttft_sigma = np.zeros(shape)
        self.itl_sigma = np.zeros(shape)
        for c in range(1, max_c + 1):
            for b, p in enumerate(centers):
                self.ttft[c, b] = model.predict("ttft_p50_s", c, p).value
                self.itl[c, b] = model.predict("itl_p50_s", c, p).value
                self.ttft_sigma[c, b] = model.spread("ttft", c, p)
                self.itl_sigma[c, b] = model.spread("itl", c, p)
        self.ttft[0], self.itl[0] = self.ttft[1], self.itl[1]
        self.ttft_sigma[0], self.itl_sigma[0] = self.ttft_sigma[1], self.itl_sigma[1]

    def bin(self, prompt_tokens: float) -> int:
        return int(np.clip(np.searchsorted(self.edges, prompt_tokens) - 1, 0, len(self.edges) - 2))


@dataclass
class _Wait:
    req: TrafficRequest
    arrival_t: float
    pbin: int
    j: int  # index into the traffic list


def simulate_once(
    table: _LookupTable,
    c_measured: int,
    reqs: list[TrafficRequest],
    gate: PolicyGate,
    rng: np.random.Generator,
    curve_scale: float = 1.0,
    dt: float = 0.01,
    mix: str = "inflight",
) -> tuple[list[RequestOutcome], float, float]:
    """Returns (outcomes, mean in-flight while busy, share of busy time beyond measured load)."""
    n = len(reqs)
    i = 0
    t = 0.0
    waiting: list[_Wait] = []
    inflight_by_rule: dict[int, int] = {}

    # Running requests, kept as parallel numpy arrays for speed.
    idx = np.empty(0, dtype=int)          # index into reqs
    rule = np.empty(0, dtype=int)
    pbin = np.empty(0, dtype=int)
    first_t = np.empty(0)
    progress = np.empty(0)
    needed = np.empty(0)
    itl_mult = np.empty(0)
    ptoks = np.empty(0)                   # prompt tokens of each running request

    admit_t = np.full(n, np.nan)
    first_tok = np.full(n, np.nan)
    done_t = np.full(n, np.nan)

    busy_steps = 0
    extrap_steps = 0
    dirty = True            # re-run the gate only when something changed ...
    next_recheck = 0.0      # ... or once per simulated second (time windows)
    inflight_sum = 0.0
    horizon = (reqs[-1].ts if reqs else 0.0) * 50 + 3600

    while i < n or waiting or idx.size:
        if not waiting and idx.size == 0 and i < n and reqs[i].ts > t:
            t = reqs[i].ts  # nothing happening: jump to the next arrival
        while i < n and reqs[i].ts <= t:
            waiting.append(_Wait(reqs[i], reqs[i].ts, table.bin(reqs[i].prompt_tokens), i))
            i += 1
            dirty = True
        if t >= next_recheck:
            dirty = True
            next_recheck = t + 1.0

        if waiting and dirty:
            dirty = False
            chosen = gate.select(waiting, t, inflight_by_rule, int(idx.size))
            if chosen:
                c_after = min(table.max_c, int(idx.size) + len(chosen))
                # Server cost depends on everything in flight, not just this request:
                # with mix="inflight" the curve is read at the mean prompt length of the batch.
                mix_bin = None
                if mix == "inflight":
                    tot = float(ptoks.sum()) + sum(w.req.prompt_tokens for w, _ in chosen)
                    mix_bin = table.bin(tot / (ptoks.size + len(chosen)))
                new_idx, new_rule, new_bin, new_first, new_need, new_mult = [], [], [], [], [], []
                chosen_ids = {id(w) for w, _ in chosen}
                new_p = []
                for w, ri in chosen:
                    j = w.j
                    b = w.pbin if mix_bin is None else mix_bin
                    sig = table.ttft_sigma[c_after, b]
                    ttft = table.ttft[c_after, b] * curve_scale * math.exp(rng.normal(0, sig))
                    isig = table.itl_sigma[c_after, b]
                    new_p.append(w.req.prompt_tokens)
                    admit_t[j] = t
                    new_idx.append(j)
                    new_rule.append(ri)
                    new_bin.append(w.pbin)
                    new_first.append(t + ttft)
                    new_need.append(max(1, w.req.max_tokens - 1))
                    new_mult.append(math.exp(rng.normal(0, isig)))
                    inflight_by_rule[ri] = inflight_by_rule.get(ri, 0) + 1
                waiting = [w for w in waiting if id(w) not in chosen_ids]
                idx = np.concatenate([idx, new_idx]).astype(int)
                rule = np.concatenate([rule, new_rule]).astype(int)
                pbin = np.concatenate([pbin, new_bin]).astype(int)
                first_t = np.concatenate([first_t, new_first])
                progress = np.concatenate([progress, np.zeros(len(new_idx))])
                needed = np.concatenate([needed, new_need])
                itl_mult = np.concatenate([itl_mult, new_mult])
                ptoks = np.concatenate([ptoks, new_p])

        if idx.size:
            c_true = int(idx.size)
            c = min(table.max_c, c_true)
            busy_steps += 1
            inflight_sum += c_true
            if c_true > c_measured:
                extrap_steps += 1
            started = t >= first_t
            # Record first tokens that happened during this step.
            newly = started & np.isnan(first_tok[idx])
            if newly.any():
                first_tok[idx[newly]] = first_t[newly]
            if mix == "inflight":
                itl = table.itl[c, table.bin(float(ptoks.mean()))] * curve_scale * itl_mult
            else:
                itl = table.itl[c, pbin] * curve_scale * itl_mult
            progress = progress + np.where(started, dt / itl, 0.0)
            fin = progress >= needed
            if fin.any():
                done_t[idx[fin]] = t + dt
                for ri in rule[fin]:
                    inflight_by_rule[int(ri)] -= 1
                dirty = True
                keep = ~fin
                idx, rule, pbin = idx[keep], rule[keep], pbin[keep]
                first_t, progress, needed, itl_mult = first_t[keep], progress[keep], needed[keep], itl_mult[keep]
                ptoks = ptoks[keep]

        t += dt
        if t > horizon:
            break

    outcomes = []
    for j, r in enumerate(reqs):
        ok = not math.isnan(done_t[j])
        outcomes.append(RequestOutcome(
            req_id=r.req_id, tenant=r.tenant, workload=r.workload, arrival_t=r.ts,
            admit_t=float(admit_t[j]) if not math.isnan(admit_t[j]) else r.ts,
            first_token_t=None if math.isnan(first_tok[j]) else float(first_tok[j]),
            done_t=None if math.isnan(done_t[j]) else float(done_t[j]),
            ok=ok,
        ))
    mean_inflight = inflight_sum / busy_steps if busy_steps else 0.0
    extrap = extrap_steps / busy_steps if busy_steps else 0.0
    return outcomes, mean_inflight, extrap


BAND_METRICS = ("ttft_p50_s", "ttft_p95_s", "gateway_wait_p95_s", "e2e_p95_s", "finish_t_s",
                "slo_breach_minutes")


def simulate(
    mech: Mechanism,
    meta: TrafficMeta,
    reqs: list[TrafficRequest],
    policy: Policy,
    slos: SLOs,
    runs: int = 20,
    seed: int = 0,
    dt: float = 0.01,
    max_c: int = 1024,
    mix: str = "inflight",
) -> ScenarioResult:
    model = MechanismModel(mech)
    table = _LookupTable(model, max_c=max_c)
    gate = PolicyGate(policy, meta.start_clock)
    rng = np.random.default_rng(seed)

    per_run = []
    inflights, extraps = [], []
    for k in range(runs):
        # Run 0 is the central estimate (curves as fitted); the rest add curve uncertainty.
        scale = 1.0 if k == 0 else math.exp(rng.normal(0, mech.fit_error_mape))
        outcomes, mean_c, extrap = simulate_once(table, model.c_max, reqs, gate, rng, scale, dt, mix)
        per_run.append({g.group: g for g in summarize(outcomes, slos)})
        inflights.append(mean_c)
        extraps.append(extrap)

    groups = sorted(per_run[0].keys())
    bands: dict[str, dict[str, Band]] = {}
    central = []
    for g in groups:
        bands[g] = {}
        for m in BAND_METRICS:
            vals = [getattr(run[g], m) for run in per_run if g in run and getattr(run[g], m) is not None]
            vals = [v for v in vals if not (isinstance(v, float) and math.isnan(v))]
            if vals:
                lo, mid, hi = np.percentile(vals, [10, 50, 90])
                bands[g][m] = Band(low=float(lo), mid=float(mid), high=float(hi))
        base = per_run[0][g].model_copy()
        for m in BAND_METRICS:
            if m in bands[g]:
                setattr(base, m, bands[g][m].mid)
        central.append(base)

    notes = []
    extrap = float(np.mean(extraps))
    if extrap > 0.05:
        notes.append(
            f"{extrap:.0%} of busy time ran above the highest measured concurrency "
            f"({model.c_max}); those predictions are extrapolated - extend the sweep."
        )
    return ScenarioResult(
        kind="predicted", policy=policy.name, traffic=meta.name, mechanism_id=mech.mechanism_id,
        runs=runs, groups=central, bands=bands, mean_inflight=float(np.mean(inflights)),
        extrapolated_share=extrap, notes=notes,
    )
