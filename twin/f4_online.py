from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence
from river.drift import ADWIN, PageHinkley
from river.time_series import HoltWinters
WINDOW_SECONDS: float = 10.0
MIN_WINDOWS: int = 6
MIN_BREACH_SLOPE_S_PER_S: float = 0.002
DEFAULT_GROUPS: tuple[str, ...] = ("ChatGPT-API log", "ChatGPT-Conversation log", "GPT-4-API log", "GPT-4-Conversation log")
DEFAULT_SLO_TTFT_P95_S: dict[str, float] = {"ChatGPT-API log": 3.0, "ChatGPT-Conversation log": 3.0, "GPT-4-API log": 5.0, "GPT-4-Conversation log": 5.0}
@dataclass(frozen=True)
class OnlineWindowSample:
    t_s: float
    req_per_s: float
    ttft_p95_s: float
    itl_p95_s: float = 0.0
@dataclass
class OnlineTrend:
    group: str
    window_s: float = WINDOW_SECONDS
    alpha: float = 0.35
    beta: float = 0.15
    ttft_model: HoltWinters = field(init=False)
    load_model: HoltWinters = field(init=False)
    adwin: ADWIN = field(init=False)
    ph: PageHinkley = field(init=False)
    n_seen: int = 0
    last_t_s: float | None = None
    last_ttft_s: float = 0.0
    last_load_rps: float = 0.0
    prev_ttft_s: float | None = None
    prev_load_rps: float | None = None
    prev_t_s: float | None = None
    ttft_slope_s_per_s: float = 0.0
    load_slope: float = 0.0
    change_points: list[dict[str, Any]] = field(default_factory=list)
    def __post_init__(self) -> None:
        self.reset()
    def reset(self) -> None:
        self.ttft_model = HoltWinters(alpha=self.alpha, beta=self.beta, seasonality=0)
        self.load_model = HoltWinters(alpha=self.alpha, beta=self.beta, seasonality=0)
        self.adwin = ADWIN(delta=0.05, grace_period=3)
        self.ph = PageHinkley(min_instances=3, delta=0.005, threshold=0.25, mode="both")
        self.n_seen = 0
        self.last_t_s = None
        self.last_ttft_s = 0.0
        self.last_load_rps = 0.0
        self.prev_ttft_s = None
        self.prev_load_rps = None
        self.prev_t_s = None
        self.ttft_slope_s_per_s = 0.0
        self.load_slope = 0.0
        self.change_points = []
    def learn_one(self, sample: OnlineWindowSample | Mapping[str, Any]) -> "OnlineTrend":
        if isinstance(sample, OnlineWindowSample):
            t_s, req_rps, ttft_s = float(sample.t_s), float(sample.req_per_s), float(sample.ttft_p95_s)
        else:
            t_s = float(sample.get("t_s", self.n_seen * self.window_s))
            req_rps = float(sample.get("req_per_s", 0.0))
            tt_s = float(sample.get("ttft_p95_s", 0.0))
            ttft_s = tt_s
        if self.prev_ttft_s is not None and self.prev_t_s is not None and t_s > self.prev_t_s:
            dt = t_s - self.prev_t_s
            k = min(1.0, self.alpha * 1.5)
            self.ttft_slope_s_per_s = (1.0 - k) * self.ttft_slope_s_per_s + k * ((ttft_s - self.prev_ttft_s) / dt)
            self.load_slope = (1.0 - k) * self.load_slope + k * (((req_rps - self.prev_load_rps) / dt) if self.prev_load_rps is not None else 0.0)
        if self.n_seen >= 2:
            hw_next = float(self.ttft_model.forecast(horizon=1)[0])
            dt_step = max(1e-6, t_s - self.prev_t_s) if self.prev_t_s is not None and t_s > self.prev_t_s else self.window_s
            self.ttft_slope_s_per_s = 0.5 * self.ttft_slope_s_per_s + 0.5 * ((hw_next - self.last_ttft_s) / dt_step)
        self.ttft_model.learn_one(ttft_s)
        self.load_model.learn_one(req_rps)
        self.adwin.update(ttft_s)
        if self.adwin.drift_detected:
            sh = round(ttft_s - (self.prev_ttft_s if self.prev_ttft_s is not None else ttft_s), 4)
            self.change_points.append({"t": f"{t_s:.1f}s", "metric": "ttft_p95_s", "shift": sh, "detector": "ADWIN"})
        self.ph.update(ttft_s)
        if self.ph.drift_detected:
            sh = round(ttft_s - (self.prev_ttft_s if self.prev_ttft_s is not None else ttft_s), 4)
            self.change_points.append({"t": f"{t_s:.1f}s", "metric": "ttft_p95_s", "shift": sh, "detector": "PageHinkley"})
        self.prev_t_s = self.last_t_s = t_s
        self.prev_ttft_s = self.last_ttft_s = ttft_s
        self.prev_load_rps = self.last_load_rps = req_rps
        self.n_seen += 1
        return self
    def predict_one(self, slo_target_s: float = 3.0) -> float | None:
        if self.ttft_slope_s_per_s < MIN_BREACH_SLOPE_S_PER_S or self.n_seen < 2:
            return None
        if self.last_ttft_s >= slo_target_s:
            return 0.0
        steps = max(1, min(120, int((slo_target_s - self.last_ttft_s) / max(self.ttft_slope_s_per_s * self.window_s, 1e-6))))
        if self.n_seen >= 4:
            for h_idx, val in enumerate(self.ttft_model.forecast(horizon=steps), start=1):
                if float(val) >= slo_target_s:
                    return round(h_idx * self.window_s, 4)
        return round((slo_target_s - self.last_ttft_s) / self.ttft_slope_s_per_s, 4)
    def group_summary(self) -> dict[str, Any]:
        return {"load_slope": round(self.load_slope, 6), "ttft_slope_ms_per_min": round(self.ttft_slope_s_per_s * 60000.0, 6), "change_points": list(self.change_points)}
def build_online_trend_payload(trackers: Mapping[str, OnlineTrend], slo_targets: Mapping[str, float] | None = None, min_windows: int = MIN_WINDOWS) -> dict[str, Any]:
    targets = dict(DEFAULT_SLO_TTFT_P95_S)
    if slo_targets:
        targets.update(slo_targets)
    groups = list(DEFAULT_GROUPS) + [g for g in trackers if g not in DEFAULT_GROUPS]
    counts = [trackers[g].n_seen for g in groups if g in trackers]
    per_group = {g: (trackers[g].group_summary() if g in trackers else {"load_slope": 0.0, "ttft_slope_ms_per_min": 0.0, "change_points": []}) for g in groups}
    if not counts or min(counts) < min_windows:
        return {"trend": {"slo_breach_eta_s": None, "eta_low_s": None, "eta_high_s": None, "confidence": "INSUFFICIENT_DATA", "per_group": per_group}}
    etas = [float(eta) for g in groups if g in trackers for eta in [trackers[g].predict_one(float(targets.get(g, 3.0)))] if eta is not None]
    if not etas:
        return {"trend": {"slo_breach_eta_s": None, "eta_low_s": None, "eta_high_s": None, "confidence": "OK", "per_group": per_group}}
    best_eta = round(min(etas), 4)
    has_cp = any(bool(trackers[g].change_points) for g in groups if g in trackers)
    return {"trend": {"slo_breach_eta_s": best_eta, "eta_low_s": round(max(0.0, best_eta * 0.92), 4), "eta_high_s": round(best_eta * 1.08, 4), "confidence": ("LOW_CONFIDENCE" if has_cp else "OK"), "per_group": per_group}}
def run_online_stream(group_series: Mapping[str, Sequence[OnlineWindowSample | Mapping[str, Any]]], slo_targets: Mapping[str, float] | None = None, window_s: float = WINDOW_SECONDS, min_windows: int = MIN_WINDOWS) -> dict[str, Any]:
    groups = list(DEFAULT_GROUPS) + [g for g in group_series if g not in DEFAULT_GROUPS]
    trackers = {g: OnlineTrend(group=g, window_s=window_s) for g in groups}
    max_len = max((len(v) for v in group_series.values()), default=0)
    for idx in range(max_len):
        for g in groups:
            seq = group_series.get(g, [])
            if idx < len(seq):
                trackers[g].learn_one(seq[idx])
    return build_online_trend_payload(trackers, slo_targets=slo_targets, min_windows=min_windows)
