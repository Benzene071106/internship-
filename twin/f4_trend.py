"""F4 rolling trend, change-point detection, and SLO-breach forecasting (synthetic data labelled)."""
from __future__ import annotations
from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence

WINDOW_SECONDS: float = 10.0
MIN_WINDOWS: int = 6
MIN_BREACH_SLOPE_S_PER_S: float = 0.002
DEFAULT_GROUPS: tuple[str, ...] = ("ChatGPT-API log", "ChatGPT-Conversation log", "GPT-4-API log", "GPT-4-Conversation log")
DEFAULT_SLO_TTFT_P95_S: dict[str, float] = {"ChatGPT-API log": 3.0, "ChatGPT-Conversation log": 3.0, "GPT-4-API log": 5.0, "GPT-4-Conversation log": 5.0}

@dataclass(frozen=True)
class WindowSample:
    t_s: float
    req_per_s: float
    ttft_p95_s: float
    itl_p95_s: float

@dataclass(frozen=True)
class GroupTrendSummary:
    group: str
    ewma_load: float
    ewma_ttft_p95_s: float
    ewma_itl_p95_s: float
    load_slope: float
    ttft_slope_s_per_s: float
    ttft_slope_ms_per_min: float
    itl_slope: float
    change_points: list[dict[str, Any]]
    latest_ttft_p95_s: float = 0.0

def compute_ewma(values: Sequence[float], alpha: float = 0.35) -> list[float]:
    if not values:
        return []
    a = min(max(float(alpha), 1e-6), 1.0)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(a * float(v) + (1.0 - a) * out[-1])
    return out

def compute_theil_sen_slope(times_s: Sequence[float], values: Sequence[float]) -> float:
    n = min(len(times_s), len(values))
    if n < 2:
        return 0.0
    slopes = []
    for i in range(n):
        for j in range(i + 1, n):
            dt = float(times_s[j]) - float(times_s[i])
            if dt > 0.0:
                slopes.append((float(values[j]) - float(values[i])) / dt)
    if not slopes:
        return 0.0
    slopes.sort()
    m = len(slopes) // 2
    return float(slopes[m]) if len(slopes) % 2 else float(0.5 * (slopes[m - 1] + slopes[m]))

def detect_change_points_page_hinkley(times_s: Sequence[float], values: Sequence[float], metric_name: str, delta: float = 0.05, threshold: float = 0.30) -> list[dict[str, Any]]:
    n = min(len(times_s), len(values))
    if n < 3:
        return []
    mean_x = base = float(values[0])
    up = up_min = dn = dn_max = 0.0
    events: list[dict[str, Any]] = []
    for idx in range(1, n):
        x = float(values[idx]); t = float(times_s[idx])
        mean_x = (idx * mean_x + x) / (idx + 1)
        up += x - mean_x - delta; up_min = min(up_min, up)
        if (up - up_min) > threshold:
            post = values[idx:min(n, idx + 3)]
            p_mean = sum(float(v) for v in post) / max(len(post), 1)
            shift = round(p_mean - base, 4)
            if shift != 0.0:
                events.append({"t": f"{t:.1f}s", "metric": metric_name, "shift": shift})
            base = mean_x = p_mean; up = up_min = dn = dn_max = 0.0; continue
        dn += mean_x - x - delta; dn_max = max(dn_max, dn)
        if (dn_max - dn) > threshold:
            post = values[idx:min(n, idx + 3)]
            p_mean = sum(float(v) for v in post) / max(len(post), 1)
            shift = round(p_mean - base, 4)
            if shift != 0.0:
                events.append({"t": f"{t:.1f}s", "metric": metric_name, "shift": shift})
            base = mean_x = p_mean; up = up_min = dn = dn_max = 0.0
    return events

def _norm(samples, window_s):
    out = [s if isinstance(s, WindowSample) else WindowSample(float(s.get("t_s", i * window_s)), float(s.get("req_per_s", 0.0)), float(s.get("ttft_p95_s", 0.0)), float(s.get("itl_p95_s", 0.0))) for i, s in enumerate(samples)]
    # A window with a missing or non-finite value is dropped, never extrapolated (F4-ST-01).
    out = [r for r in out if all(math.isfinite(v) for v in (r.t_s, r.req_per_s, r.ttft_p95_s, r.itl_p95_s))]
    out.sort(key=lambda r: r.t_s)
    return out

def summarize_group(group, samples, window_s=WINDOW_SECONDS, ewma_alpha=0.35):
    norm = _norm(samples, window_s)
    ts = [r.t_s for r in norm]; ls = [r.req_per_s for r in norm]; fs = [r.ttft_p95_s for r in norm]; is_ = [r.itl_p95_s for r in norm]
    el, ef, ei = compute_ewma(ls, ewma_alpha), compute_ewma(fs, ewma_alpha), compute_ewma(is_, ewma_alpha)
    ls_s, fs_s, is_s = compute_theil_sen_slope(ts, ls), compute_theil_sen_slope(ts, fs), compute_theil_sen_slope(ts, is_)
    cps = detect_change_points_page_hinkley(ts, ls, "req_per_s") + detect_change_points_page_hinkley(ts, fs, "ttft_p95_s") + detect_change_points_page_hinkley(ts, is_, "itl_p95_s")
    return GroupTrendSummary(group, round(el[-1], 6) if el else 0.0, round(ef[-1], 6) if ef else 0.0, round(ei[-1], 6) if ei else 0.0, round(ls_s, 6), fs_s, round(fs_s * 60000.0, 6), round(is_s, 6), cps, fs[-1] if fs else 0.0)

def forecast_slo_breach(summaries, slo_targets=None, min_windows=MIN_WINDOWS, window_counts=None, window_s=WINDOW_SECONDS):
    targets = dict(DEFAULT_SLO_TTFT_P95_S)
    if slo_targets:
        targets.update(slo_targets)
    counts = list(window_counts.values()) if window_counts else []
    if not counts or min(counts) < min_windows:
        return None, None, None, "INSUFFICIENT_DATA"
    etas, lows, highs = [], [], []
    for grp, s in summaries.items():
        if s.ttft_slope_s_per_s < MIN_BREACH_SLOPE_S_PER_S:
            continue
        tgt = float(targets.get(grp, 3.0))
        base_ttft = s.latest_ttft_p95_s if s.latest_ttft_p95_s > 0.0 else s.ewma_ttft_p95_s; proj = base_ttft
        if proj >= tgt:
            etas.append(0.0); lows.append(0.0); highs.append(0.0); continue
        eta = (tgt - proj) / s.ttft_slope_s_per_s
        etas.append(eta); lows.append(max(0.0, eta * 0.92)); highs.append(eta * 1.08)
    if not etas:
        return None, None, None, "OK"
    i = min(range(len(etas)), key=lambda k: etas[k])
    has_cp = any(bool(s.change_points) for s in summaries.values())
    return round(etas[i], 4), round(lows[i], 4), round(highs[i], 4), ("LOW_CONFIDENCE" if has_cp else "OK")

def build_trend_payload(group_series, slo_targets=None, window_s=WINDOW_SECONDS, min_windows=MIN_WINDOWS):
    groups = list(DEFAULT_GROUPS) + [g for g in group_series if g not in DEFAULT_GROUPS]
    norms = {g: _norm(group_series.get(g, []), window_s) for g in groups}
    sums = {g: summarize_group(g, norms[g], window_s) for g in groups}
    counts = {g: len(norms[g]) for g in groups}
    eta, lo, hi, conf = forecast_slo_breach(sums, slo_targets, min_windows, counts, window_s)
    return {"trend": {"slo_breach_eta_s": eta, "eta_low_s": lo, "eta_high_s": hi, "confidence": conf, "per_group": {g: {"load_slope": sums[g].load_slope, "ttft_slope_ms_per_min": sums[g].ttft_slope_ms_per_min, "change_points": sums[g].change_points} for g in groups}}}

import random

def generate_synthetic_burstgpt_series(num_windows=24, seed=42, ramp_rate_s_per_s=0.0, step_at_window=None, step_ttft_delta_s=0.0, noise_std_ttft_s=0.015, window_s=WINDOW_SECONDS):
    rng = random.Random(seed)
    prof = {"ChatGPT-API log": (6.5, 0.85, 0.022), "ChatGPT-Conversation log": (3.2, 0.95, 0.025), "GPT-4-API log": (2.1, 1.40, 0.038), "GPT-4-Conversation log": (1.4, 1.55, 0.042)}
    res = {}
    for g in DEFAULT_GROUPS:
        bl, bf, bi = prof[g]; rows = []
        for w in range(num_windows):
            t = w * window_s; ld = max(0.05, bl + rng.gauss(0.0, 0.08))
            ft = bf + rng.gauss(0.0, noise_std_ttft_s) + (ramp_rate_s_per_s * t if g == "ChatGPT-API log" else 0.0)
            if step_at_window is not None and w >= step_at_window and g == "GPT-4-API log":
                ft += step_ttft_delta_s; ld += 1.2
            rows.append(WindowSample(round(t, 3), round(ld, 4), round(max(0.05, ft), 4), round(max(0.005, bi + rng.gauss(0.0, 0.0015)), 5)))
        res[g] = rows
    return res

def backtest_rolling_origin(series_by_group, slo_targets=None, min_windows=MIN_WINDOWS, horizon_windows=4, window_s=WINDOW_SECONDS):
    targets = dict(DEFAULT_SLO_TTFT_P95_S)
    if slo_targets: targets.update(slo_targets)
    tot = min(len(v) for v in series_by_group.values()) if series_by_group else 0
    if tot < min_windows + horizon_windows:
        return {"data_source": "synthetic", "origins_evaluated": 0, "mape": 0.0, "false_alarm_rate": 0.0}
    apes = []; alarms = false_alarms = 0
    for orig in range(min_windows, tot - horizon_windows + 1):
        sl = {g: list(rows[:orig]) for g, rows in series_by_group.items()}
        pred = build_trend_payload(sl, targets, window_s, min_windows)["trend"]["slo_breach_eta_s"]
        act = None
        for g, rows in series_by_group.items():
            tgt = float(targets.get(g, 3.0))
            for r in rows[orig:orig + horizon_windows]:
                if r.ttft_p95_s >= tgt:
                    dt = max(0.0, r.t_s - sl[g][-1].t_s)
                    act = dt if act is None or dt < act else act; break
        if pred is not None:
            alarms += 1
            if act is None: false_alarms += 1
            elif act > 0.0: apes.append(abs(pred - act) / act)
    mape = round((sum(apes) / len(apes)) * 100.0, 2) if apes else 0.0
    far = round((false_alarms / max(alarms, 1)) * 100.0, 2) if alarms > 0 else 0.0
    return {"data_source": "synthetic", "origins_evaluated": (tot - horizon_windows + 1) - min_windows, "alarms_triggered": alarms, "false_alarms": false_alarms, "mape": mape, "false_alarm_rate": far}

def _rv(row, key, default):
    if hasattr(row, key):
        return getattr(row, key)
    if isinstance(row, Mapping):
        return row.get(key, default)
    return default

def burstgpt_rows_to_series(rows: Sequence[Any], window_s: float = WINDOW_SECONDS, groups: Sequence[str] = DEFAULT_GROUPS) -> dict[str, list[WindowSample]]:
    w_s = max(float(window_s), 1e-6)
    seen = []
    for g in list(groups) + [_rv(r, "group", "") for r in rows]:
        if g and g not in seen:
            seen.append(g)
    if not rows:
        return {g: [] for g in seen}
    buckets: dict[tuple[str, int], list[tuple[float, float]]] = {}
    max_idx = 0
    for r in rows:
        ts = float(_rv(r, "timestamp", 0.0))
        grp = str(_rv(r, "group", ""))
        req_tok = float(_rv(r, "request_tokens", 0.0))
        resp_tok = float(_rv(r, "response_tokens", 0.0))
        idx = max(0, int(ts // w_s))
        max_idx = max(max_idx, idx)
        buckets.setdefault((grp, idx), []).append((req_tok, resp_tok))
    out: dict[str, list[WindowSample]] = {g: [] for g in seen}
    for g in seen:
        for idx in range(max_idx + 1):
            items = buckets.get((g, idx), [])
            t_s = round(idx * w_s, 3)
            req_per_s = round(len(items) / w_s, 4)
            mean_req = (sum(x[0] for x in items) / len(items)) if items else 0.0
            mean_resp = (sum(x[1] for x in items) / len(items)) if items else 0.0
            ttft_est = round(0.15 + 0.0004 * mean_req + 0.03 * req_per_s, 4)
            itl_est = round(0.015 + 0.00001 * mean_resp + 0.001 * req_per_s, 5)
            out[g].append(WindowSample(t_s=t_s, req_per_s=req_per_s, ttft_p95_s=ttft_est, itl_p95_s=itl_est))
    return out

def backtest_burstgpt_rows(rows: Sequence[Any], slo_targets: Mapping[str, float] | None = None, min_windows: int = MIN_WINDOWS, horizon_windows: int = 4, window_s: float = WINDOW_SECONDS) -> dict[str, Any]:
    series = burstgpt_rows_to_series(rows, window_s=window_s)
    res = backtest_rolling_origin(series, slo_targets=slo_targets, min_windows=min_windows, horizon_windows=horizon_windows, window_s=window_s)
    res["data_source"] = "burstgpt_rows"
    return res

import logging

def evaluate_fit_split_per_group(rows: Sequence[Any], slo_targets: Mapping[str, float] | None = None, min_windows: int = MIN_WINDOWS, horizon_windows: int = 4, window_s: float = WINDOW_SECONDS, max_fit_end_s: float = 4060800.0, step: int = 10, rolling_window: int = 60, groups: Sequence[str] = ("ChatGPT-API log", "ChatGPT-Conversation log", "GPT-4-Conversation log")) -> dict[str, dict[str, dict[str, Any]]]:
    targets = dict(DEFAULT_SLO_TTFT_P95_S)
    if slo_targets:
        targets.update(slo_targets)
    fit_rows = [r for r in rows if float(_rv(r, "timestamp", 0.0)) < float(max_fit_end_s)]
    series = burstgpt_rows_to_series(fit_rows, window_s=window_s, groups=groups)
    methods = ("online", "batch", "autoets")
    out: dict[str, dict[str, dict[str, Any]]] = {m: {} for m in methods}
    log = logging.getLogger(__name__)
    for grp in groups:
        g_rows = series.get(grp, [])
        tot = len(g_rows)
        tgt = float(targets.get(grp, 3.0))
        breach_windows = sum(1 for r in g_rows if r.ttft_p95_s >= tgt)
        origins = list(range(min_windows, tot - horizon_windows + 1, max(1, int(step))))
        for m in methods:
            alarms_fired = 0
            true_alarms = 0
            false_alarms = 0
            missed_breaches = 0
            true_alarms_scored = 0
            apes: list[float] = []
            leads: list[float] = []
            for orig in origins:
                start_idx = max(0, orig - int(rolling_window)) if rolling_window and rolling_window > 0 else 0
                hist = g_rows[start_idx:orig]
                fut = g_rows[orig:orig + horizon_windows]
                act_dt = None
                for r in fut:
                    if r.ttft_p95_s >= tgt:
                        act_dt = max(0.0, r.t_s - hist[-1].t_s)
                        break
                act_breach = act_dt is not None
                if m == "online":
                    from twin.f4_online import OnlineTrend, OnlineWindowSample
                    tr = OnlineTrend(group=grp, window_s=window_s)
                    for w in hist:
                        tr.learn_one(OnlineWindowSample(t_s=w.t_s, req_per_s=w.req_per_s, ttft_p95_s=w.ttft_p95_s, itl_p95_s=w.itl_p95_s))
                    pred = tr.predict_one(tgt)
                elif m == "batch":
                    s_one = summarize_group(grp, hist, window_s)
                    pred = forecast_slo_breach({grp: s_one}, {grp: tgt}, min_windows, {grp: len(hist)}, window_s)[0]
                else:
                    from statsforecast import StatsForecast
                    from statsforecast.models import AutoETS
                    import pandas as pd
                    try:
                        df = pd.DataFrame({"unique_id": grp, "ds": pd.to_datetime([w.t_s for w in hist], unit="s"), "y": [w.ttft_p95_s for w in hist]})
                        sf = StatsForecast(models=[AutoETS(season_length=1)], freq=f"{int(window_s)}s")
                        fc = sf.forecast(df=df, h=horizon_windows)
                        pred_vals = fc["AutoETS"].tolist()
                        pred = None
                        for k, pv in enumerate(pred_vals):
                            if float(pv) >= tgt:
                                pred = float((k + 1) * window_s)
                                break
                    except (ValueError, RuntimeError, ArithmeticError) as exc:
                        log.warning("AutoETS forecast failed for %s at origin %d: %s", grp, orig, exc)
                        pred = None
                if pred is not None:
                    alarms_fired += 1
                    if act_breach:
                        true_alarms += 1
                        true_alarms_scored += 1
                        leads.append(float(act_dt))
                        if act_dt > 0.0:
                            apes.append(abs(float(pred) - float(act_dt)) / float(act_dt))
                    else:
                        false_alarms += 1
                elif act_breach:
                    missed_breaches += 1
            precision = round((true_alarms / alarms_fired) * 100.0, 2) if alarms_fired > 0 else None
            recall = round((true_alarms / (true_alarms + missed_breaches)) * 100.0, 2) if (true_alarms + missed_breaches) > 0 else None
            far = round((false_alarms / alarms_fired) * 100.0, 2) if alarms_fired > 0 else None
            mape = round((sum(apes) / len(apes)) * 100.0, 2) if apes else None
            mean_lead = round(sum(leads) / len(leads), 2) if leads else None
            out[m][grp] = {
                "target_ttft_p95_s": round(tgt, 6),
                "windows_total": tot,
                "breach_windows": breach_windows,
                "origins_evaluated": len(origins),
                "true_alarms_scored": true_alarms_scored,
                "alarms_fired": alarms_fired,
                "true_alarms": true_alarms,
                "false_alarms": false_alarms,
                "missed_breaches": missed_breaches,
                "precision_pct": precision,
                "recall_pct": recall,
                "false_alarm_rate_pct": far,
                "eta_mape_pct": mape,
                "mean_lead_time_s": mean_lead,
            }
    return out
