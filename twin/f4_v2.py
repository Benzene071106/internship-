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
    """Choose maximum validation recall under a false-positive-rate budget."""
    positive = event > 0
    negatives = (~positive).sum()
    if not negatives:
        raise ValueError("threshold validation needs at least one non-event origin")
    candidates = []
    for threshold in np.unique(np.r_[0, probability, 1]):
        alarm = probability > threshold
        false_positive_rate = np.count_nonzero(alarm & ~positive) / negatives
        if false_positive_rate <= false_positive_target:
            candidates.append((np.count_nonzero(alarm & positive), -false_positive_rate, threshold))
    return float(max(candidates)[2])

