"""Chronological, onset-only F4 evaluation within the BurstGPT FIT partition."""
from dataclasses import dataclass
from pathlib import Path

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
