"""Track split-specific prediction drift without triggering on one bad window."""
from collections import deque
from dataclasses import dataclass
import math
from pathlib import Path
from statistics import mean, median
from typing import Literal

import yaml


Split = Literal["in_dist", "ood"]


def absolute_percentage_error(predicted: float, observed: float) -> float | None:
    return abs(predicted - observed) / abs(observed) if observed != 0 else None


@dataclass(frozen=True)
class DriftConfig:
    window_size: int
    consecutive_windows: int
    median_ape_limit: float = 0.30
    p90_ape_limit: float | None = None
    knee_ape_limit: float | None = None
    coverage_min: float | None = None

    def __post_init__(self):
        for key in ("window_size", "consecutive_windows"):
            value = getattr(self, key)
            if type(value) is not int or value < 1:
                raise ValueError(f"{key} must be a positive integer")
        for value in (self.median_ape_limit, self.p90_ape_limit, self.knee_ape_limit, self.coverage_min):
            if value is not None and (not math.isfinite(value) or value < 0):
                raise ValueError("thresholds must be finite and nonnegative")
        if self.coverage_min is not None and self.coverage_min > 1:
            raise ValueError("coverage_min must be at most one")

    @classmethod
    def from_file(cls, path: Path = Path(__file__).with_name("config.yaml")) -> "DriftConfig":
        return cls(**yaml.safe_load(path.read_text(encoding="utf-8"))["drift"])


@dataclass(frozen=True)
class Observation:
    predicted: float
    observed: float
    regime: Literal["knee", "other"]
    split: Split
    interval: tuple[float, float] | None = None

    def __post_init__(self):
        if self.regime not in ("knee", "other") or self.split not in ("in_dist", "ood"):
            raise ValueError("invalid regime or split")
        if not all(math.isfinite(value) for value in (self.predicted, self.observed)):
            raise ValueError("predicted and observed values must be finite")
        if self.interval is not None:
            low, high = self.interval
            if not math.isfinite(low) or not math.isfinite(high) or low > high:
                raise ValueError("interval bounds must be finite and ordered")


@dataclass(frozen=True)
class WindowReport:
    split: Split
    rows: int
    ape_samples: int
    knee_samples: int
    interval_samples: int
    median_ape: float | None
    p90_ape: float | None
    knee_ape: float | None
    coverage: float | None
    sharpness: float | None
    breaches: tuple[str, ...]
    needs_recalibration: bool


@dataclass
class _State:
    rows: deque
    bad_windows: int = 0
    good_windows: int = 0
    active: bool = False


class DriftTracker:
    def __init__(self, config: DriftConfig):
        self.config = config
        self.windows = {split: _State(deque(maxlen=config.window_size)) for split in ("in_dist", "ood")}

    @property
    def needs_recalibration(self) -> bool:
        return any(state.active for state in self.windows.values())

    def add(self, sample: Observation) -> WindowReport | None:
        state = self.windows[sample.split]
        state.rows.append(sample)
        if len(state.rows) < self.config.window_size:
            return None
        ape, knee, covered, widths = [], [], [], []
        for row in state.rows:
            error = absolute_percentage_error(row.predicted, row.observed)
            if error is not None:
                ape.append(error)
                if row.regime == "knee":
                    knee.append(error)
            if row.interval is not None:
                low, high = row.interval
                covered.append(low <= row.observed <= high)
                widths.append(high - low)
        typical = median(ape) if ape else None
        p90 = sorted(ape)[math.ceil(len(ape) * 0.9) - 1] if ape else None
        knee_ape = median(knee) if knee else None
        coverage = mean(covered) if covered else None
        checks = (("median_ape", typical, self.config.median_ape_limit),
                  ("p90_ape", p90, self.config.p90_ape_limit),
                  ("knee_ape", knee_ape, self.config.knee_ape_limit))
        comparable = [(name, value > limit) for name, value, limit in checks
                      if value is not None and limit is not None]
        if coverage is not None and self.config.coverage_min is not None:
            comparable.append(("coverage", coverage < self.config.coverage_min))
        breaches = tuple(name for name, failed in comparable if failed)
        complete = (len(ape) == len(state.rows)
                    and all(value is not None for _, value, limit in checks if limit is not None)
                    and (self.config.coverage_min is None or len(covered) == len(state.rows)))
        if breaches:
            state.bad_windows += 1
            state.good_windows = 0
            if state.bad_windows >= self.config.consecutive_windows:
                state.active = True
        elif comparable and complete:
            state.bad_windows = 0
            state.good_windows += 1
            if state.good_windows >= self.config.consecutive_windows:
                state.active = False
        else:
            # A window without usable evidence cannot extend either streak.
            state.bad_windows = state.good_windows = 0
        return WindowReport(sample.split, len(state.rows), len(ape), len(knee), len(covered),
                            typical, p90, knee_ape, coverage, mean(widths) if widths else None,
                            breaches, state.active)
