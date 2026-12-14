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

