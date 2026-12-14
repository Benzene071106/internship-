"""Chronological, onset-only F4 evaluation within the BurstGPT FIT partition."""
from collections import defaultdict
from dataclasses import dataclass, replace
import json
from pathlib import Path

import numpy as np
import yaml

from twinpipe.burstgpt import load


ROOT = Path(__file__).resolve().parents[1]
WINDOW_S = 60
DAY_S = 24 * 60 * 60
TRAIN_S = 838_080  # 9.7 days
CALIBRATION_S = 4 * DAY_S
VALIDATION_S = 4 * DAY_S


@dataclass(frozen=True)
class Split:
    train: slice
    calibration: slice
    validation: slice
    test: slice


def chronological_split(windows, train=TRAIN_S // WINDOW_S,
                        calibration=CALIBRATION_S // WINDOW_S, validation=VALIDATION_S // WINDOW_S):
    if min(train, calibration, validation) < 1 or windows <= train + calibration + validation:
        raise ValueError("FIT trace must cover non-empty training, calibration, validation and later test windows")
    return Split(slice(0, train), slice(train, train + calibration),
                 slice(train + calibration, train + calibration + validation),
                 slice(train + calibration + validation, windows))


def read_fit_trace(data, config=ROOT / "configs/burstgpt_split.yaml"):
    config = yaml.safe_load(Path(config).read_text(encoding="utf-8"))
    start, end = config["fit"]
    windows = (end - start) // WINDOW_S
    split = chronological_split(windows)
    rows = load(data, config).rows
    counts = {name: 0 for name in ("train", "calibration", "validation", "test")}
    for row in rows:
        index = (row.timestamp - start) // WINDOW_S
        for name, bounds in vars(split).items():
            if bounds.start <= index < bounds.stop:
                counts[name] += 1
                break
    if any(count == 0 for count in counts.values()):
        raise ValueError("verified FIT traffic must be present in all four chronological splits")
    return rows, start, split, counts

# BurstGPT has arrival timestamps and token lengths, with no completion time.
RESIDENCE_S = 2.0


@dataclass(frozen=True)
class GroupWindows:
    load: np.ndarray
    shape_totals: np.ndarray
    formula_ttft_p99: np.ndarray


def build_windows(rows, start, windows):
    by_group = defaultdict(list)
    for row in rows:
        index = (row.timestamp - start) // WINDOW_S
        if 0 <= index < windows:
            by_group[row.group].append((index, row.request_tokens, row.response_tokens))
    result = {}
    for group, entries in by_group.items():
        index, prompt, output = np.asarray(entries, dtype=np.int64).T
        counts = np.bincount(index, minlength=windows)
        prompt_sums = np.bincount(index, weights=prompt, minlength=windows)
        output_sums = np.bincount(index, weights=output, minlength=windows)
        rate = counts / WINDOW_S
        token_proxy = (prompt_sums + output_sums) * RESIDENCE_S / WINDOW_S
        present = counts > 0
        ranked = prompt[np.lexsort((prompt, index))]
        starts = np.cumsum(counts) - counts
        rank = (99 * counts[present] + 99) // 100 - 1
        formula = np.zeros(windows)
        formula[present] = 0.15 + 0.0004 * ranked[starts[present] + rank] + 0.03 * rate[present]
        result[group] = GroupWindows(np.column_stack((rate, token_proxy)),
                                     np.column_stack((prompt_sums, output_sums)), formula)
    return result


@dataclass(frozen=True)
class TailCurve:
    shape: tuple[int, int]
    grid: np.ndarray
    ttft_p99_proxy: np.ndarray
    observed_min: float

    def concurrency(self, load):
        rate, tokens = np.moveaxis(np.asarray(load), -1, 0)
        return np.maximum(rate * RESIDENCE_S, tokens / sum(self.shape))

    def predict(self, load):
        concurrency = self.concurrency(load)
        estimate = np.interp(concurrency, self.grid, self.ttft_p99_proxy)
        return np.where(concurrency > 0, estimate, 0.0)


def f1_tail_curves():
    # F1 has measured client p50/p95 but no p99. Under a lognormal tail,
    # extrapolate the p99 using their ratio. This remains a modeled quantile.
    from twin import f1_nested, f1_validation

    points, _, _ = f1_validation.screen(f1_validation.load_sweep())
    lock = json.loads(f1_nested.LOCK.read_text(encoding="utf-8"))
    if lock["historical_source"] != f1_validation.PUBLISHED:
        raise ValueError("F1 locked historical source does not match the loaded sweep")
    predict = f1_nested.fit_candidate(points, lock["selected"], lock["fixed_parameters"])
    curves = []
    for shape in f1_validation.groups(points):
        rows = [p for p in points if p.shape == shape]
        anchors = [p for p in rows if p.p50 and p.p50 > 0]
        if not anchors:
            raise ValueError(f"F1 p50 is unavailable for {shape}")
        grid = np.arange(1, max(p.c for p in rows) + 1)
        ratio = np.interp(grid, [p.c for p in anchors], [max(1, p.ttft / p.p50) for p in anchors])
        fitted = np.array([predict(replace(rows[0], c=int(level))) for level in grid])
        p99 = fitted * ratio ** (2.326347874 / 1.644853627 - 1)
        curves.append(TailCurve((rows[0].prompt, rows[0].output), grid, p99, min(p.c for p in rows)))
    return curves


def nearest_curve(curves, windows, train):
    total = windows.shape_totals[train].sum(axis=0)
    count = windows.load[train, 0].sum() * WINDOW_S
    if not count:
        raise ValueError("group has no training requests")
    shape = np.maximum(total / count, 1)
    return min(curves, key=lambda curve: np.linalg.norm(np.log(np.asarray(curve.shape) / shape)))


HORIZON_WINDOWS = 4
WEEK_WINDOWS = 7 * DAY_S // WINDOW_S
METHODS = ("F4-v2", "persistence", "seasonal-naive", "AutoETS")


def seasonal_features(windows):
    # The trace starts at relative time zero, so the phase is repeatable.
    # The weekday index is relative to the trace, with no assumed calendar date.
    seconds = np.arange(windows) * WINDOW_S
    phase = 2 * np.pi * (seconds % DAY_S) / DAY_S
    weekday = (seconds // DAY_S) % 7
    return np.column_stack((np.ones(windows), np.sin(phase), np.cos(phase),
                            np.sin(2 * phase), np.cos(2 * phase),
                            np.eye(7)[weekday, 1:]))


def seasonal_load(load, train):
    design = seasonal_features(len(load))
    weights, *_ = np.linalg.lstsq(design[train], np.log1p(load[train]), rcond=None)
    return np.maximum(np.expm1(design @ weights), 0)


def autoets_forecast(values, steps):
    try:
        from statsforecast.models import AutoETS
    except ImportError as exc:
        raise RuntimeError("install statsforecast==2.0.3 to evaluate the AutoETS comparison") from exc
    model = AutoETS(season_length=1, model="ZZN").fit(np.asarray(values, dtype=float))
    prediction = np.asarray(model.predict(h=steps)["mean"])
    if not np.isfinite(prediction).all():
        raise ValueError("AutoETS returned non-finite predictions")
    return np.maximum(prediction, 0)


def seasonal_naive(values, origins, horizon=HORIZON_WINDOWS):
    offsets = np.arange(1, horizon + 1)
    if horizon >= WEEK_WINDOWS or min(origins) + 1 < WEEK_WINDOWS:
        raise ValueError("seasonal-naive requires an observed previous week")
    return values[origins[:, None] + offsets - WEEK_WINDOWS]


@dataclass(frozen=True)
class Forecasts:
    origins: np.ndarray
    load_paths: np.ndarray
    paths: dict


def forecast(windows, split, curve, predict_ets=autoets_forecast, horizon=HORIZON_WINDOWS):
    load, values = windows.load, windows.formula_ttft_p99
    start = split.train.stop
    origins = np.arange(start - 1, len(values) - horizon)
    ahead = np.arange(1, horizon + 1)
    future_indices = origins[:, None] + ahead
    relative_indices = future_indices - start
    seasonal = seasonal_load(load, split.train)
    ets_load = np.column_stack([predict_ets(column[split.train], len(load) - start) for column in load.T])
    # Fixed 50/50 ensemble. A decaying residual uses the latest observed load
    # to adapt the seasonal component without fitting parameters on test days.
    recent_residual = load[origins, None] - seasonal[origins, None]
    adjusted = seasonal[future_indices] + recent_residual * (0.5 ** ahead[None, :, None])
    load_paths = np.maximum(0.5 * adjusted + 0.5 * ets_load[relative_indices], 0)
    return Forecasts(origins, load_paths, {
        "F4-v2": curve.predict(load_paths),
        "persistence": np.repeat(values[origins, None], horizon, axis=1),
        "seasonal-naive": seasonal_naive(values, origins, horizon),
        "AutoETS": predict_ets(values[split.train], len(values) - start)[relative_indices],
    })


FALSE_POSITIVE_TARGET = 0.05


def segment_mask(origins, bounds, horizon=HORIZON_WINDOWS):
    return (origins >= bounds.start) & (origins + horizon < bounds.stop)


def onset_events(values, origins, target, horizon=HORIZON_WINDOWS):
    """Extend the existing onset rule to vectorized per-origin outcomes."""
    future = values[origins[:, None] + np.arange(1, horizon + 1)]
    crossed = future >= target
    eligible = values[origins] < target
    return future, eligible, np.where(crossed.any(axis=1), crossed.argmax(axis=1) + 1, 0)


@dataclass(frozen=True)
class Calibration:
    peak_residuals: np.ndarray
    median_by_lead: np.ndarray

    @classmethod
    def fit(cls, paths, actual, calibration_mask):
        if not calibration_mask.any():
            raise ValueError("no eligible calibration origins")
        predictions, future = paths[calibration_mask], actual[calibration_mask]
        residuals = np.log1p(future) - np.log1p(predictions)
        peak_residuals = np.log1p(future.max(axis=1)) - np.log1p(predictions.max(axis=1))
        return cls(np.sort(peak_residuals), np.median(residuals, axis=0))

    def forecast(self, paths, target):
        peak = np.log1p(paths.max(axis=1))
        below = np.searchsorted(self.peak_residuals, np.log1p(target) - peak)
        probability = 1 - below / len(self.peak_residuals)
        band = np.maximum(np.expm1(peak[:, None] + np.quantile(self.peak_residuals, [0.05, 0.95])), 0)
        median_paths = np.expm1(np.log1p(paths) + self.median_by_lead)
        crossing = median_paths >= target
        # Risk may exceed threshold while the median path never crosses it.
        eta = np.where(crossing.any(axis=1), crossing.argmax(axis=1), median_paths.argmax(axis=1)) + 1
        return probability, eta, band


def choose_threshold(probability, event, false_positive_target=FALSE_POSITIVE_TARGET):
    """Select a positive-hit validation rule within the false-positive-rate budget."""
    positive = event > 0
    negatives = (~positive).sum()
    if not negatives:
        return None
    candidates = []
    for threshold in np.unique(np.r_[0, probability, 1]):
        alarm = probability > threshold
        hits = np.count_nonzero(alarm & positive)
        false_alarms = np.count_nonzero(alarm & ~positive)
        if hits and false_alarms / negatives <= false_positive_target:
            candidates.append((-hits, false_alarms, float(threshold)))
    return min(candidates)[2] if candidates else None


def ranking_diagnostics(probability, event):
    """ROC area and step-integrated precision-recall area (average precision)."""
    positive = event > 0
    positives = int(positive.sum())
    negatives = int(len(positive) - positives)
    result = {"positives": positives, "negatives": negatives, "roc_auc": None, "pr_auc": None,
              "max_positive_probability": float(probability[positive].max()) if positives else None}
    if not positives:
        return result
    order = np.argsort(-probability)
    scores = probability[order]
    # Equal scores cross one threshold together, independent of input order.
    thresholds = np.r_[np.flatnonzero(scores[:-1] != scores[1:]), len(scores) - 1]
    true_positives = np.cumsum(positive[order])[thresholds]
    recall = np.r_[0, true_positives / positives]
    predicted_positives = thresholds + 1
    result["pr_auc"] = float(np.sum(np.diff(recall) * true_positives / predicted_positives))
    if negatives:
        false_positive_rate = np.r_[0, (predicted_positives - true_positives) / negatives]
        result["roc_auc"] = float(np.sum(np.diff(false_positive_rate) * (recall[1:] + recall[:-1]) / 2))
    return result


def debounce_scores(probabilities, eligible, origins):
    """Apply the same two-window alarm rule at validation and test time."""
    result = np.zeros_like(probabilities)
    consecutive = eligible[1:] & eligible[:-1] & (np.diff(origins) == 1)
    result[1:] = np.where(consecutive, np.minimum(probabilities[1:], probabilities[:-1]), 0)
    return result


def point_alarm(paths, target):
    breaches = paths >= target
    return np.where(breaches.any(axis=1), breaches.argmax(axis=1) + 1, 0)


def score_by_day(origins, actual_eta, predicted_eta, *, draws=1000, seed=7):
    day = origins * WINDOW_S // DAY_S
    days, index = np.unique(day, return_inverse=True)
    if not len(days):
        raise ValueError("no eligible test origins")
    event, alarm = actual_eta > 0, predicted_eta > 0
    true_alarm = event & alarm
    eta_scored = true_alarm & (actual_eta >= 2)
    ape = np.zeros(len(day))
    ape[eta_scored] = abs(actual_eta[eta_scored] - predicted_eta[eta_scored]) / actual_eta[eta_scored]
    totals = np.array([np.bincount(index, weights=value, minlength=len(days))
                       for value in (true_alarm, alarm, event, eta_scored, ape,
                                     np.where(true_alarm, actual_eta * WINDOW_S, 0))]).T

    def metrics(values):
        tp, fired, positives, eta_count, eta_sum, lead_sum = np.moveaxis(values, -1, 0)
        pairs = [(100 * tp, fired), (100 * tp, positives), (100 * (fired - tp), fired),
                 (100 * eta_sum, eta_count), (lead_sum, tp)]
        return np.stack([np.divide(num, denom, out=np.full(np.shape(num), np.nan), where=denom > 0)
                         for num, denom in pairs], axis=-1)

    rng = np.random.default_rng(seed)
    resampled = totals[rng.integers(0, len(days), (draws, len(days)))].sum(axis=1)
    point = metrics(totals.sum(axis=0))
    intervals = []
    for estimate, distribution in zip(point, metrics(resampled).T, strict=True):
        finite = distribution[np.isfinite(distribution)]
        intervals.append((float(estimate), *map(float, np.percentile(finite, [2.5, 97.5])))
                         if np.isfinite(estimate) and len(finite) else None)
    return {"metrics": intervals, "events": int(event.sum()), "alarms": int(alarm.sum()),
            "hits": int(true_alarm.sum()), "eta_events": int(eta_scored.sum()), "days": len(days)}


def proxy_target(labels, train):
    active = labels[train]
    active = active[active > 0]
    if not len(active):
        raise ValueError("group has no positive FIT training target")
    return float(np.quantile(active, 0.99, method="higher"))


def evaluate_group(windows, split, curve, predict_ets=autoets_forecast):
    forecasted = forecast(windows, split, curve, predict_ets)
    origins = forecasted.origins
    labels = windows.formula_ttft_p99
    target = proxy_target(labels, split.train)
    actual, eligible, onset = onset_events(labels, origins, target)
    masks = {name: eligible & segment_mask(origins, getattr(split, name))
             for name in ("calibration", "validation", "test")}
    paths = forecasted.paths["F4-v2"]
    calibration = Calibration.fit(paths, actual, masks["calibration"])
    probability, eta, band = calibration.forecast(paths, target)
    # Reset the debounce state at split boundaries, just as it resets while
    # an observed window is already in breach.
    validation, test = masks["validation"], masks["test"]
    validation_score = debounce_scores(probability, validation, origins)[validation]
    threshold = choose_threshold(validation_score, onset[validation])
    status = "no_feasible_operating_point" if threshold is None else "selected"
    validation_fpr = None
    alarms = {method: point_alarm(method_paths, target) for method, method_paths in forecasted.paths.items()
              if method != "F4-v2"}
    if threshold is not None:
        validation_negative = onset[validation] == 0
        validation_fpr = float(((validation_score > threshold) & validation_negative).sum()
                               / validation_negative.sum())
        test_score = debounce_scores(probability, test, origins)
        alarms["F4-v2"] = np.where(test_score > threshold, eta, 0)
    data = {method: score_by_day(origins[test], onset[test], requested[test]) for method, requested in alarms.items()}
    data.setdefault("F4-v2", None)
    diagnostics = {name: ranking_diagnostics(probability[mask], onset[mask])
                   for name, mask in (("validation", validation), ("test", test))}
    peak = actual[test].max(axis=1)
    b = band[test]
    test_mask = segment_mask(origins, split.test)
    unique_onsets = len(np.unique((origins + onset)[test & (onset > 0)]))
    concurrency = curve.concurrency(forecasted.load_paths[test])
    return {
        "target": target, "threshold": threshold, "status": status, "validation_fpr": validation_fpr,
        "methods": data, "diagnostics": diagnostics,
        "test_origins": int(test.sum()), "skipped": int((test_mask & ~eligible).sum()), "unique_onsets": unique_onsets,
        "shape": curve.shape, "below_support": float(np.mean(concurrency < curve.observed_min)),
        "above_support": float(np.mean(concurrency > curve.grid[-1])),
        "peak_coverage": float(np.mean((peak >= b[:, 0]) & (peak <= b[:, 1]))),
        "peak_width_s": float(np.mean(b[:, 1] - b[:, 0])),
    }


def format_metric(interval):
    if interval is None:
        return "—"
    estimate, low, high = interval
    return f"{estimate:.1f} [{low:.1f}, {high:.1f}]"


def render_report(split, counts, results):
    lines = [
        "# F4-v2 chronological onset-only evaluation", "",
        "## Evidence and protocol", "",
        "- **Formula-generated TTFT.** BurstGPT records arrival timestamps and token lengths. Per-request TTFT is "
        "`0.15 + 0.0004 × prompt_tokens + 0.03 × group requests/s`. Within each 60 s window, take nearest-rank "
        "p99. Empty windows serve no requests and are assigned 0 for onset labeling. The per-group event "
        "threshold is the training-only 99th percentile of active-window labels, an experimental proxy threshold.",
        "- **Measured TTFT.** No measured TTFT series is paired with these BurstGPT windows. There are no measured "
        "onset metrics in this report. The frozen historical F1 sweep contributes its measured client p50/p95 "
        "only. The predicted p99 extrapolates that ratio under a lognormal tail assumption.",
        "- **Load inputs.** Request rate is observed from timestamp counts. Tokens in flight are estimated as token "
        "arrival rate × a fixed 2 s residence time. Forecast concurrency is the larger of request rate × 2 s "
        "and estimated in-flight tokens divided by the chosen shape's token count. Shape is chosen from training "
        "traffic and held fixed. F1 is extrapolated below its first observed level and capped at its highest grid level.",
        "- **Split.** All four splits are inside the verified project FIT partition. The project's final held-out "
        "partition remains sealed. Training uses the first 9.7 days. The next four days calibrate residuals, the "
        "following four choose the alarm threshold, and all later FIT days form the test. A four-window horizon "
        "never crosses a split boundary.",
        "- **Models.** F4-v2 uses hour-of-day harmonics, relative weekday terms and an equally weighted AutoETS load "
        "forecast, with a decaying correction from the latest observed load. AutoETS baselines and ensemble "
        "components are fitted once on training days. Seasonal-naive uses the same window one week ago. "
        "Persistence repeats the latest fully observed window.",
        "- **Alarm policy.** Empirical residuals estimate the probability of a breach anywhere in the next four "
        "windows. Select the threshold on the validation split by maximizing recall with a 5% false-positive-rate "
        "budget. F4-v2 needs two consecutive eligible origins above threshold. The other methods alarm when "
        "their predicted path first crosses the target.",
        "- **Scoring.** Origins already in breach are skipped. Scored positive origins can predict the same "
        "onset, so unique onsets are listed separately. ETA MAPE uses matching alarms with at least two windows "
        "until the onset, and lead time averages the observed time to onset over all matching alarms. "
        "Results from this 60 s, chronological, FIT-only protocol cannot be compared directly with "
        "[the earlier unsplit 10 s evaluation](f4_trend.md). "
        "Brackets show 95% percentile intervals from 1,000 resamples of whole test days, conditional on the fitted models. "
        "Undefined metrics are shown as —. These are proxy results without hardware verification.",
        "", "| Split | Trace day range | Accepted requests |", "|---|---:|---:|",
    ]
    for name, bounds in vars(split).items():
        lines.append(f"| {name} | [{bounds.start * WINDOW_S / DAY_S:.1f}, {bounds.stop * WINDOW_S / DAY_S:.1f}) "
                     f"| {counts[name]:,} |")
    lines.extend(["", "## Formula-generated TTFT results", "",
                  "| Group | Method | Positive origins | Alarms / hits | Precision % | Recall % | FDR % | ETA MAPE % | Lead s |",
                  "|---|---|---:|---:|---:|---:|---:|---:|---:|"])
    for group, result in results.items():
        for method in METHODS:
            row = result["methods"][method]
            if row is None:
                positives = result["diagnostics"]["test"]["positives"]
                lines.append(f"| {group} | {method} | {positives:,} | No alarm rule found on validation "
                             "| — | — | — | — | — |")
                continue
            metrics = " | ".join(map(format_metric, row["metrics"]))
            lines.append(f"| {group} | {method} | {row['events']:,} | {row['alarms']:,} / {row['hits']:,} | {metrics} |")
    lines.extend(["", "| Group | Unique onsets | Test days | Scored origins | Skipped ongoing | Proxy target s | Alarm threshold | Validation FPR % | Peak band coverage % | Mean width s | F1 shape | Below / above observed load % |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|"])
    for group, row in results.items():
        days = row["methods"]["seasonal-naive"]["days"]
        threshold = "—" if row["threshold"] is None else f"{row['threshold']:.4f}"
        validation_fpr = "—" if row["validation_fpr"] is None else f"{100 * row['validation_fpr']:.2f}"
        lines.append(f"| {group} | {row['unique_onsets']:,} | {days} | {row['test_origins']:,} | {row['skipped']:,} "
                     f"| {row['target']:.4f} | {threshold} | {validation_fpr} "
                     f"| {100 * row['peak_coverage']:.1f} | {row['peak_width_s']:.3f} "
                     f"| {'×'.join(map(str, row['shape']))} | {100 * row['below_support']:.1f} / {100 * row['above_support']:.1f} |")
    lines.extend(["", "## Threshold-free diagnostics", "",
                  "These scores use raw probabilities at eligible origins before debounce. PR-AUC is average "
                  "precision (a step integral). Validation and test are scored separately. The diagnostics do "
                  "not participate in threshold selection.", "",
                  "| Group | Split | Positive origins | Negative origins | ROC-AUC | PR-AUC | Max positive probability |",
                  "|---|---|---:|---:|---:|---:|---:|"])
    for group, row in results.items():
        for name, diag in row["diagnostics"].items():
            scores = ["—" if diag[key] is None else f"{diag[key]:.4f}"
                      for key in ("roc_auc", "pr_auc", "max_positive_probability")]
            lines.append(f"| {group} | {name} | {diag['positives']:,} | {diag['negatives']:,} | "
                         + " | ".join(scores) + " |")
    lines.extend(["", "## Comparison with seasonal-naive", ""])
    if all(row["status"] == "no_feasible_operating_point" for row in results.values()):
        lines.extend(["No alarm rule was found on validation for any F4-v2 group. F4-v2 therefore has no "
                      "thresholded test metrics to compare. Seasonal-naive was the only baseline with alarms.", ""])
    if all(row["below_support"] == 1 for row in results.values()):
        lines.extend(["All scored F4-v2 forecast loads were below the observed F1 concurrency range. "
                      "The tail output depends on extrapolation at this load.", ""])
    for group, row in results.items():
        precision, recall, fdr = map(format_metric, row["methods"]["seasonal-naive"]["metrics"][:3])
        lines.append(f"- {group} seasonal-naive percentages (95% day-bootstrap intervals) "
                     f"**precision** {precision}, **recall** {recall}, **FDR** {fdr}.")
    lines.extend(["", "Reproduce from the repository root with the SHA-256-pinned public trace and the full F1 Git history. [BurstGPT source](https://github.com/HPMLL/BurstGPT)", "",
                  "```bash", "python -m pip install statsforecast==2.0.3",
                  "python -m twin.f4_v2 --data data/BurstGPT_1.csv --out docs/f4_v2_results.md", "```", ""])
    return "\n".join(lines)


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data/BurstGPT_1.csv")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    rows, start, split, counts = read_fit_trace(args.data)
    groups = build_windows(rows, start, split.test.stop)
    curves = f1_tail_curves()
    results = {group: evaluate_group(windows, split, nearest_curve(curves, windows, split.train))
               for group, windows in sorted(groups.items())}
    args.out.write_text(render_report(split, counts, results), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
