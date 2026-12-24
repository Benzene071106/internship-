"""Has the model stopped describing the server? Judged on pairs from shadow mode, never on the load itself."""
from __future__ import annotations

from pathlib import Path
from statistics import median
from typing import Iterable

from pydantic import BaseModel, ConfigDict, Field
import yaml

CONFIG = Path(__file__).resolve().parents[1] / "configs" / "twin_lifecycle.yaml"


class DriftConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    window: int = Field(20, gt=0)
    min_pairs: int = Field(10, gt=0)
    consecutive: int = Field(3, gt=0)
    max_median_ape: float = Field(0.30, gt=0)
    min_coverage: float = Field(0.80, ge=0, le=1)
    min_gain: float = Field(0.02, ge=0)


def load_drift_config(path: Path = CONFIG) -> DriftConfig:
    return DriftConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def metrics(pairs: list[dict]) -> dict:
    """Errors relative to what was observed. The knee, where a small change in load matters most, is also on its own."""
    def errors(rows):
        return sorted(abs(p["predicted"] / p["observed"] - 1) for p in rows)
    ape, knee = errors(pairs), errors(p for p in pairs if p["knee"])
    return {"pairs": len(pairs), "median_ape": median(ape), "p90_ape": ape[int(0.9 * (len(ape) - 1))],
            "knee_pairs": len(knee), "knee_median_ape": median(knee) if knee else None,
            "coverage": sum(p["inside"] for p in pairs) / len(pairs),
            "sharpness": median((p["upper"] - p["lower"]) / p["predicted"] for p in pairs)}


def assess(pairs: Iterable[dict], config: DriftConfig) -> dict:
    """OK, DRIFT or NOT_ENOUGH_DATA after all pairs, in order of time, with the numbers of the newest window."""
    pairs = list(pairs)
    scored = [p for p in pairs if p["outside"] is None]
    found = {"state": "NOT_ENOUGH_DATA", "outside_region": len(pairs) - len(scored), "reasons": []}
    if len(scored) < config.min_pairs:
        return {**found, "pairs": len(scored)}
    drifted, streak = False, 0
    for end in range(config.min_pairs, len(scored) + 1):
        now = metrics(scored[max(0, end - config.window):end])
        reasons = []
        if now["median_ape"] > config.max_median_ape:
            reasons.append(f"median error {now['median_ape']:.0%} is above {config.max_median_ape:.0%}")
        if now["coverage"] < config.min_coverage:
            reasons.append(f"only {now['coverage']:.0%} of the measurements are inside the predicted range")
        streak = streak + 1 if bool(reasons) != drifted else 0  # results in a row that speak against the present state
        if streak >= config.consecutive:
            drifted, streak = not drifted, 0
    return {**found, **now, "state": "DRIFT" if drifted else "OK", "reasons": reasons}
