"""Turn per-request outcomes into per-group summaries (same code for predicted and measured)."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Optional

import numpy as np
import yaml

from .contracts import GroupSummary, RequestOutcome


class SLOs:
    """Per-group TTFT targets, checked in fixed time windows.

    YAML:
        window_s: 10
        targets:
          AIML/ai-tutor: {ttft_p95_s: 1.5}
    """

    def __init__(self, window_s: float = 60.0, targets: Optional[dict[str, float]] = None):
        self.window_s = window_s
        self.targets = targets or {}

    @classmethod
    def load(cls, path: Optional[Path]) -> "SLOs":
        if path is None:
            return cls()
        d = yaml.safe_load(Path(path).read_text()) or {}
        targets = {k: float(v["ttft_p95_s"]) for k, v in (d.get("targets") or {}).items()}
        return cls(float(d.get("window_s", 60.0)), targets)


def group_key(tenant: str, workload: str) -> str:
    return f"{tenant}/{workload}"


def _p(vals: list[float], q: float) -> float:
    return float(np.percentile(vals, q)) if vals else float("nan")


def summarize(outcomes: list[RequestOutcome], slos: SLOs) -> list[GroupSummary]:
    groups: dict[str, list[RequestOutcome]] = defaultdict(list)
    for o in outcomes:
        groups[group_key(o.tenant, o.workload)].append(o)

    out: list[GroupSummary] = []
    for g, items in sorted(groups.items()):
        ok = [o for o in items if o.ok and o.first_token_t is not None and o.done_t is not None]
        ttft = [o.ttft_total_s for o in ok]
        breach: Optional[float] = None
        if g in slos.targets and ok:
            buckets: dict[int, list[float]] = defaultdict(list)
            for o in ok:
                buckets[int(o.arrival_t // slos.window_s)].append(o.ttft_total_s)
            bad = sum(1 for v in buckets.values() if _p(v, 95) > slos.targets[g])
            breach = bad * slos.window_s / 60.0
        out.append(GroupSummary(
            group=g,
            n=len(items),
            ok_rate=len(ok) / len(items) if items else 0.0,
            ttft_p50_s=_p(ttft, 50),
            ttft_p95_s=_p(ttft, 95),
            gateway_wait_p95_s=_p([o.gateway_wait_s for o in ok], 95),
            e2e_p95_s=_p([o.done_t - o.arrival_t for o in ok], 95),
            finish_t_s=max((o.done_t for o in ok), default=float("nan")),
            slo_breach_minutes=breach,
        ))
    return out
