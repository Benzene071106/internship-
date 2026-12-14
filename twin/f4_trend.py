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

def _row_timestamp(row: Any) -> float:
    for key in ("timestamp", "Timestamp", "t_s", "ts"):
        v = _safe_float(_rv(row, key, None))
        if math.isfinite(v):
            return v
    return 0.0


def _row_group(row: Any) -> str:
    grp = _rv(row, "group", None)
    if grp:
        return str(grp).strip().removesuffix("-None")
    model = _rv(row, "Model", None) or _rv(row, "model", None)
    log_type = _rv(row, "Log Type", None) or _rv(row, "log_type", None)
    if model and log_type:
        m_s = str(model).strip()
        l_s = str(log_type).strip()
        if l_s.lower().endswith(" log"):
            prefix = l_s[:-4].strip()
            return f"{m_s}-{prefix} log".removesuffix("-None")
        return f"{m_s}-{l_s}".removesuffix("-None")
    return str(model or log_type or "").strip().removesuffix("-None")


def _row_req_tokens(row: Any) -> float:
    for key in ("request_tokens", "Request tokens", "req_tokens"):
        v = _safe_float(_rv(row, key, None))
        if math.isfinite(v):
            return v
    return 0.0


def _row_resp_tokens(row: Any) -> float:
    for key in ("response_tokens", "Response tokens", "resp_tokens"):
        v = _safe_float(_rv(row, key, None))
        if math.isfinite(v):
            return v
    return 0.0


def _rv(row, key, default):
    if hasattr(row, key):
        return getattr(row, key)
    if isinstance(row, Mapping):
        return row.get(key, default)
    return default

def burstgpt_rows_to_series(rows: Sequence[Any], window_s: float = WINDOW_SECONDS, groups: Sequence[str] = DEFAULT_GROUPS) -> dict[str, list[WindowSample]]:
    w_s = max(float(window_s), 1e-6)
    seen = []
    for g in list(groups) + [_row_group(r) for r in rows]:
        if g and g not in seen:
            seen.append(g)
    if not rows:
        return {g: [] for g in seen}
    buckets: dict[tuple[str, int], list[tuple[float, float]]] = {}
    max_idx = 0
    for r in rows:
        ts = _row_timestamp(r)
        grp = _row_group(r)
        req_tok = _row_req_tokens(r)
        resp_tok = _row_resp_tokens(r)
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

def _safe_float(val: Any) -> float:
    if val is None or isinstance(val, bool):
        return float("nan")
    try:
        out = float(str(val).strip())
    except (TypeError, ValueError):
        return float("nan")
    return out if math.isfinite(out) else float("nan")


def _find_breach_onset(hist: Sequence[WindowSample], fut: Sequence[WindowSample], tgt: float, window_s: float) -> float | None:
    if not hist or not fut:
        return None
    prev_val = float(hist[-1].ttft_p95_s)
    if not math.isfinite(prev_val) or prev_val >= tgt:
        return None
    for k, r in enumerate(fut):
        cur_val = float(r.ttft_p95_s)
        if math.isfinite(cur_val) and prev_val < tgt and cur_val >= tgt:
            dt = float(r.t_s) - float(hist[-1].t_s)
            return max(float((k + 1) * window_s), dt if dt > 0.0 else float((k + 1) * window_s))
        if math.isfinite(cur_val):
            prev_val = cur_val
    return None


def _predict_linear_3w(hist, tgt: float, horizon_windows: int, window_s: float):
    pts = [(float(w.t_s), float(w.ttft_p95_s)) for w in hist[-3:] if math.isfinite(float(w.t_s)) and math.isfinite(float(w.ttft_p95_s))]
    if len(pts) < 2:
        return None
    t0 = pts[-1][0]
    xs = [t - t0 for t, _ in pts]
    ys = [y for _, y in pts]
    n = float(len(xs))
    mx = sum(xs) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    if denom <= 0.0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
    intercept = my - slope * mx
    for k in range(1, max(1, int(horizon_windows)) + 1):
        dt = float(k) * float(window_s)
        y_hat = intercept + slope * dt
        if math.isfinite(y_hat) and y_hat >= tgt:
            return dt
    return None


def _predict_seasonal_naive(g_rows, hist, tgt: float, horizon_windows: int, window_s: float, day_s: float = 86400.0):
    if not hist or not g_rows:
        return None
    anchor_t = float(hist[-1].t_s) - float(day_s)
    if anchor_t < 0.0:
        return None
    w_s = max(float(window_s), 1e-6)
    by_t = {float(r.t_s): float(r.ttft_p95_s) for r in g_rows if math.isfinite(float(r.t_s)) and math.isfinite(float(r.ttft_p95_s))}
    for k in range(1, max(1, int(horizon_windows)) + 1):
        dt = float(k) * w_s
        target_t = round(anchor_t + dt, 3)
        val = by_t.get(target_t)
        if val is None:
            closest = min(by_t.items(), key=lambda kv: abs(kv[0] - target_t), default=None)
            if closest is not None and abs(closest[0] - target_t) <= 0.5 * w_s:
                val = closest[1]
        if val is not None and val >= tgt:
            return dt
    return None


def _evaluate_series_onsets(
    series_by_group: Mapping[str, Sequence[WindowSample]],
    *,
    targets: Mapping[str, float],
    min_windows: int,
    horizon_windows: int,
    window_s: float,
    step: int,
    rolling_window: int,
    groups: Sequence[str],
    methods: Sequence[str],
) -> dict[str, dict[str, dict[str, Any]]]:
    method_list = tuple(methods)
    out: dict[str, dict[str, dict[str, Any]]] = {m: {} for m in method_list}
    log = logging.getLogger(__name__)
    min_eta_dt = 2.0 * float(window_s)

    for raw_grp in groups:
        grp = str(raw_grp).removesuffix("-None")
        g_rows = list(series_by_group.get(raw_grp) or series_by_group.get(grp) or [])
        tot = len(g_rows)
        tgt = float(targets.get(grp, targets.get(raw_grp, 3.0)))
        breach_windows = sum(1 for r in g_rows if math.isfinite(r.ttft_p95_s) and r.ttft_p95_s >= tgt)
        origins = list(range(min_windows, tot - horizon_windows + 1, max(1, int(step))))

        for m in method_list:
            alarms_fired = true_alarms = false_alarms = missed_breaches = 0
            eligible_origins = onset_events = eta_events = 0
            apes: list[float] = []
            leads: list[float] = []

            for orig in origins:
                start_idx = max(0, orig - int(rolling_window)) if rolling_window and rolling_window > 0 else 0
                hist = g_rows[start_idx:orig]
                fut = g_rows[orig:orig + horizon_windows]
                if not hist or not math.isfinite(hist[-1].ttft_p95_s) or hist[-1].ttft_p95_s >= tgt:
                    continue
                eligible_origins += 1
                act_dt = _find_breach_onset(hist, fut, tgt, window_s)
                act_breach = act_dt is not None
                if act_breach:
                    onset_events += 1

                if m == "online":
                    from twin.f4_online import OnlineTrend, OnlineWindowSample
                    tr = OnlineTrend(group=grp, window_s=window_s)
                    for w in hist:
                        tr.learn_one(OnlineWindowSample(t_s=w.t_s, req_per_s=w.req_per_s, ttft_p95_s=w.ttft_p95_s, itl_p95_s=w.itl_p95_s))
                    pred = tr.predict_one(tgt)
                elif m == "batch":
                    pred = forecast_slo_breach({grp: summarize_group(grp, hist, window_s)}, {grp: tgt}, min_windows, {grp: len(hist)}, window_s)[0]
                elif m == "autoets":
                    try:
                        from statsforecast import StatsForecast
                        from statsforecast.models import AutoETS
                        import pandas as pd
                        df = pd.DataFrame({"unique_id": grp, "ds": pd.to_datetime([w.t_s for w in hist], unit="s"), "y": [w.ttft_p95_s for w in hist]})
                        fc = StatsForecast(models=[AutoETS(season_length=1)], freq=f"{int(window_s)}s").forecast(df=df, h=horizon_windows)
                        pred = next((float((k + 1) * window_s) for k, pv in enumerate(fc["AutoETS"].tolist()) if float(pv) >= tgt), None)
                    except (ImportError, ValueError, RuntimeError, ArithmeticError) as exc:
                        log.warning("AutoETS forecast unavailable/failed for %s at origin %d: %s", grp, orig, exc)
                        pred = None
                elif m == "linear_3w":
                    pred = _predict_linear_3w(hist, tgt, horizon_windows, window_s)
                elif m == "seasonal_naive":
                    pred = _predict_seasonal_naive(g_rows, hist, tgt, horizon_windows, window_s)
                else:
                    # Persistence on eligible non-breaching origins does not predict a new onset
                    pred = None

                if pred is not None:
                    alarms_fired += 1
                    if act_breach:
                        true_alarms += 1
                        leads.append(float(act_dt))
                        if float(act_dt) >= min_eta_dt:
                            eta_events += 1
                            apes.append(abs(float(pred) - float(act_dt)) / float(act_dt))
                    else:
                        false_alarms += 1
                elif act_breach:
                    missed_breaches += 1

            recall = round((true_alarms / (true_alarms + missed_breaches)) * 100.0, 2) if (true_alarms + missed_breaches) > 0 else None
            fdr = round((false_alarms / alarms_fired) * 100.0, 2) if alarms_fired > 0 else None
            if eta_events < 30:
                eta_error: float | str = f"too few events (n={eta_events})"
            else:
                eta_error = round((sum(apes) / len(apes)) * 100.0, 2)
            mean_lead = round(sum(leads) / len(leads), 2) if leads else None
            out[m][grp] = {
                "target_ttft_p95_s": round(tgt, 6),
                "windows_total": tot,
                "breach_windows": breach_windows,
                "origins_evaluated": eligible_origins,
                "breach_onsets": onset_events,
                "alarms_fired": alarms_fired,
                "true_alarms": true_alarms,
                "false_alarms": false_alarms,
                "missed_breaches": missed_breaches,
                "recall_pct": recall,
                "false_discovery_pct": fdr,
                "eta_error_pct": eta_error,
                "eta_events": eta_events,
                "mean_lead_time_s": mean_lead,
            }
    return out


def evaluate_fit_split_per_group(
    rows: Sequence[Any],
    slo_targets: Mapping[str, float] | None = None,
    min_windows: int = MIN_WINDOWS,
    horizon_windows: int = 4,
    window_s: float = WINDOW_SECONDS,
    max_fit_end_s: float = 4060800.0,
    step: int = 10,
    rolling_window: int = 60,
    groups: Sequence[str] = DEFAULT_GROUPS,
    methods: Sequence[str] = ("online", "batch", "autoets", "linear_3w", "seasonal_naive"),
) -> dict[str, dict[str, dict[str, Any]]]:
    targets = dict(DEFAULT_SLO_TTFT_P95_S)
    if slo_targets:
        for k, v in slo_targets.items():
            targets[str(k).removesuffix("-None")] = float(v)
    clean_groups = tuple(str(g).removesuffix("-None") for g in groups)
    fit_rows = [r for r in rows if _row_timestamp(r) < float(max_fit_end_s)]
    series = burstgpt_rows_to_series(fit_rows, window_s=window_s, groups=clean_groups)
    return _evaluate_series_onsets(
        series,
        targets=targets,
        min_windows=min_windows,
        horizon_windows=horizon_windows,
        window_s=window_s,
        step=step,
        rolling_window=rolling_window,
        groups=clean_groups,
        methods=methods,
    )


def evaluate_measured_series_per_group(
    series_by_group: Mapping[str, Sequence[WindowSample]],
    slo_targets: Mapping[str, float] | None = None,
    min_windows: int = MIN_WINDOWS,
    horizon_windows: int = 4,
    window_s: float = WINDOW_SECONDS,
    step: int = 10,
    rolling_window: int = 60,
    groups: Sequence[str] | None = None,
    methods: Sequence[str] = ("online", "batch", "autoets", "linear_3w", "seasonal_naive"),
) -> dict[str, dict[str, dict[str, Any]]]:
    targets = dict(DEFAULT_SLO_TTFT_P95_S)
    if slo_targets:
        for k, v in slo_targets.items():
            targets[str(k).removesuffix("-None")] = float(v)
    raw_groups = tuple(groups) if groups is not None else tuple(series_by_group.keys())
    clean_groups = tuple(str(g).removesuffix("-None") for g in raw_groups)
    return _evaluate_series_onsets(
        series_by_group,
        targets=targets,
        min_windows=min_windows,
        horizon_windows=horizon_windows,
        window_s=window_s,
        step=step,
        rolling_window=rolling_window,
        groups=clean_groups,
        methods=methods,
    )


def _extract_ttft_p95_s(record: Any) -> float:
    for key in ("ttft_p95_s", "ttft_s"):
        v = _safe_float(_rv(record, key, None))
        if math.isfinite(v):
            return v
    for key in ("ttft_p95_ms", "ttft_ms"):
        v = _safe_float(_rv(record, key, None))
        if math.isfinite(v):
            return v / 1000.0
    return float("nan")


def _extract_itl_p95_s(record: Any) -> float:
    for key in ("itl_p95_s", "itl_s"):
        v = _safe_float(_rv(record, key, None))
        if math.isfinite(v):
            return v
    for key in ("itl_p95_ms", "itl_ms"):
        v = _safe_float(_rv(record, key, None))
        if math.isfinite(v):
            return v / 1000.0
    return 0.0


def _extract_time_s(record: Any, fallback_idx: int, window_s: float) -> float:
    for key in ("t_s", "timestamp_s", "timestamp", "ts"):
        v = _safe_float(_rv(record, key, None))
        if math.isfinite(v):
            return v
    return float(fallback_idx) * float(window_s)


def _extract_group(record: Any) -> str:
    grp = _rv(record, "group", None)
    if grp:
        return str(grp).removesuffix("-None")
    tenant = _rv(record, "tenant", None)
    workload = _rv(record, "workload", None)
    if tenant and workload:
        return f"{str(tenant).removesuffix('-None')}-{str(workload).removesuffix('-None')}"
    return str(tenant or workload or "default").removesuffix("-None")


def gateway_telemetry_to_series(
    records: Sequence[Any],
    window_s: float = WINDOW_SECONDS,
    groups: Sequence[str] = DEFAULT_GROUPS,
) -> dict[str, list[WindowSample]]:
    w_s = max(float(window_s), 1e-6)
    seen: list[str] = []
    for g in list(groups) + [_extract_group(r) for r in records]:
        cg = str(g).removesuffix("-None")
        if cg and cg not in seen:
            seen.append(cg)
    if not records:
        return {g: [] for g in seen}

    buckets: dict[tuple[str, int], list[WindowSample]] = {}
    max_idx = 0
    for i, r in enumerate(records):
        grp = _extract_group(r)
        t_raw = _extract_time_s(r, i, w_s)
        if not math.isfinite(t_raw):
            continue
        idx = max(0, int(t_raw // w_s))
        max_idx = max(max_idx, idx)
        ttft_s = _extract_ttft_p95_s(r)
        itl_s = _extract_itl_p95_s(r)
        req_rps_raw = _safe_float(_rv(r, "req_per_s", None))
        req_cnt_raw = _safe_float(_rv(r, "request_count", None))
        if math.isfinite(req_rps_raw):
            req_rps = req_rps_raw
        elif math.isfinite(req_cnt_raw):
            req_rps = req_cnt_raw / w_s
        else:
            req_rps = 1.0 / w_s
        sample = WindowSample(
            t_s=round(float(t_raw), 3),
            req_per_s=round(req_rps, 4),
            ttft_p95_s=ttft_s,
            itl_p95_s=itl_s,
        )
        if all(math.isfinite(v) for v in (sample.t_s, sample.req_per_s, sample.ttft_p95_s, sample.itl_p95_s)):
            buckets.setdefault((grp, idx), []).append(sample)

    out: dict[str, list[WindowSample]] = {g: [] for g in seen}
    for g in seen:
        for idx in range(max_idx + 1):
            items = buckets.get((g, idx), [])
            if not items:
                continue
            items.sort(key=lambda s: s.t_s)
            t_s = items[-1].t_s
            req_per_s = round(sum(s.req_per_s for s in items) / len(items), 4)
            ttft_p95_s = round(max(s.ttft_p95_s for s in items), 6)
            itl_p95_s = round(max(s.itl_p95_s for s in items), 6)
            out[g].append(
                WindowSample(
                    t_s=t_s,
                    req_per_s=req_per_s,
                    ttft_p95_s=ttft_p95_s,
                    itl_p95_s=itl_p95_s,
                )
            )
    return out


def evaluate_measured_ttft_persistence(
    records_or_series: Mapping[str, Sequence[WindowSample]] | Sequence[Any],
    slo_targets: Mapping[str, float] | None = None,
    min_windows: int = MIN_WINDOWS,
    horizon_windows: int = 4,
    window_s: float = WINDOW_SECONDS,
    step: int = 1,
    rolling_window: int = 60,
    groups: Sequence[str] | None = None,
) -> dict[str, dict[str, Any]]:
    targets = dict(DEFAULT_SLO_TTFT_P95_S)
    if slo_targets:
        for k, v in slo_targets.items():
            targets[str(k).removesuffix("-None")] = float(v)
    if isinstance(records_or_series, Mapping):
        series = {str(g).removesuffix("-None"): _norm(rows, window_s) for g, rows in records_or_series.items()}
    else:
        target_groups = tuple(str(g).removesuffix("-None") for g in groups) if groups is not None else tuple(
            dict.fromkeys([_extract_group(r) for r in records_or_series] or list(DEFAULT_GROUPS))
        )
        series = gateway_telemetry_to_series(records_or_series, window_s=window_s, groups=target_groups)
    eval_groups = tuple(str(g).removesuffix("-None") for g in groups) if groups is not None else tuple(series.keys())
    res = _evaluate_series_onsets(
        series,
        targets=targets,
        min_windows=min_windows,
        horizon_windows=horizon_windows,
        window_s=window_s,
        step=step,
        rolling_window=rolling_window,
        groups=eval_groups,
        methods=("persistence",),
    )["persistence"]
    report: dict[str, dict[str, Any]] = {}
    for grp, stats in res.items():
        report[grp] = {
            "baseline": "persistence",
            "metric_source": "measured_ttft",
            **stats,
        }
    return report


def _nearest_rank_p95(values: Sequence[float]) -> float:
    finite = sorted(float(v) for v in values if math.isfinite(float(v)))
    if not finite:
        return float("nan")
    rank = max(0, min(len(finite) - 1, math.ceil(0.95 * len(finite)) - 1))
    return float(finite[rank])


def _parse_bool_flag(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val) if math.isfinite(float(val)) else default
    s = str(val).strip().lower()
    if s in {"1", "true", "t", "yes", "y", "on"}:
        return True
    if s in {"0", "false", "f", "no", "n", "off", ""}:
        return False
    return default


def dgx_requests_to_series(
    rows: Sequence[Any],
    *,
    time_field: str = "started_s",
    window_s: float = WINDOW_SECONDS,
    group_name: str = "dgx",
    preserve_empty_windows: bool = True,
) -> dict[str, list[WindowSample]]:
    if time_field not in {"started_s", "finished_s"}:
        raise ValueError(f"Unsupported time_field: {time_field!r}; expected 'started_s' or 'finished_s'")
    w_s = max(float(window_s), 1e-6)
    grp = str(group_name or "dgx").removesuffix("-None")

    kept: list[tuple[float, float, float]] = []
    for r in rows:
        if not _parse_bool_flag(_rv(r, "ok", None), default=False):
            continue
        if not _parse_bool_flag(_rv(r, "in_measurement_window", None), default=False):
            continue
        t_val = _safe_float(_rv(r, time_field, None))
        if not math.isfinite(t_val):
            continue
        ttft_val = _safe_float(_rv(r, "ttft_s", None))
        itl_val = _safe_float(_rv(r, "itl_s", None))
        kept.append((t_val, ttft_val, itl_val))

    if not kept:
        return {grp: []}

    buckets: dict[int, list[tuple[float, float]]] = {}
    min_idx = int(min(x[0] for x in kept) // w_s)
    max_idx = int(max(x[0] for x in kept) // w_s)
    for t_val, ttft_val, itl_val in kept:
        idx = int(t_val // w_s)
        buckets.setdefault(idx, []).append((ttft_val, itl_val))

    out: list[WindowSample] = []
    for idx in range(min_idx, max_idx + 1):
        items = buckets.get(idx, [])
        t_s = round((idx + 1) * w_s, 3)
        if not items:
            if preserve_empty_windows:
                out.append(
                    WindowSample(
                        t_s=t_s,
                        req_per_s=0.0,
                        ttft_p95_s=float("nan"),
                        itl_p95_s=float("nan"),
                    )
                )
            continue
        req_per_s = round(len(items) / w_s, 4)
        ttft_p95 = _nearest_rank_p95([it[0] for it in items])
        itl_p95 = _nearest_rank_p95([it[1] for it in items])
        out.append(
            WindowSample(
                t_s=t_s,
                req_per_s=req_per_s,
                ttft_p95_s=round(ttft_p95, 6) if math.isfinite(ttft_p95) else float("nan"),
                itl_p95_s=round(itl_p95, 6) if math.isfinite(itl_p95) else float("nan"),
            )
        )
    return {grp: out}
