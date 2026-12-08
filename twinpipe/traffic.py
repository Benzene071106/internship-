"""Department-tagged traffic: generate a synthetic day or import a real gateway log.

Traffic is stored as JSON Lines (one ``TrafficRequest`` per line) plus a
``<file>.meta.json`` sidecar with the name, start clock and duration.
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np
import yaml

from .contracts import TrafficMeta, TrafficRequest


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #
def meta_path(path: Path) -> Path:
    return path.with_name(path.name + ".meta.json")


def save_traffic(path: Path, meta: TrafficMeta, reqs: list[TrafficRequest]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for r in sorted(reqs, key=lambda r: r.ts):
            f.write(r.model_dump_json() + "\n")
    meta_path(path).write_text(meta.model_dump_json(indent=2))


def load_traffic(path: Path) -> tuple[TrafficMeta, list[TrafficRequest]]:
    path = Path(path)
    reqs = [TrafficRequest.model_validate_json(line) for line in path.read_text().splitlines() if line.strip()]
    mp = meta_path(path)
    if mp.exists():
        meta = TrafficMeta.model_validate_json(mp.read_text())
    else:
        meta = TrafficMeta(name=path.stem, duration_s=max((r.ts for r in reqs), default=0.0),
                           source="imported", n_requests=len(reqs))
    return meta, sorted(reqs, key=lambda r: r.ts)


# --------------------------------------------------------------------------- #
# Synthetic traffic
# --------------------------------------------------------------------------- #
def _sampler(spec: dict, rng: np.random.Generator):
    dist = spec.get("dist", "fixed")
    lo, hi = spec.get("min", 1), spec.get("max", 10**6)
    if dist == "fixed":
        return lambda: int(spec["value"])
    if dist == "choice":
        vals = spec["values"]
        return lambda: int(rng.choice(vals))
    if dist == "lognormal":
        mu, sigma = math.log(spec["median"]), spec.get("sigma", 0.5)
        return lambda: int(min(hi, max(lo, round(rng.lognormal(mu, sigma)))))
    if dist == "uniform":
        return lambda: int(rng.integers(spec["min"], spec["max"] + 1))
    raise ValueError(f"unknown dist {dist!r}")


def _rate_multiplier(profile: Optional[list[list[float]]], t: float) -> float:
    """Piecewise-linear multiplier over time: [[t0, m0], [t1, m1], ...]."""
    if not profile:
        return 1.0
    ts = [p[0] for p in profile]
    ms = [p[1] for p in profile]
    return float(np.interp(t, ts, ms))


def synthesize(cfg: dict) -> tuple[TrafficMeta, list[TrafficRequest]]:
    rng = np.random.default_rng(cfg.get("seed", 0))
    duration = float(cfg["duration_s"])
    reqs: list[TrafficRequest] = []
    for si, st in enumerate(cfg["streams"]):
        p_tok = _sampler(st["prompt_tokens"], rng)
        m_tok = _sampler(st["max_tokens"], rng)
        kind = st.get("kind", "poisson")
        times: list[float] = []
        if kind == "poisson":
            # Thinning: draw at the peak rate, keep with probability rate(t)/peak.
            base = float(st["rate_rps"])
            peak = base * max((p[1] for p in st.get("profile", [[0, 1.0]])), default=1.0)
            t = float(st.get("start_s", 0.0))
            end = float(st.get("end_s", duration))
            while True:
                t += rng.exponential(1.0 / peak)
                if t >= end:
                    break
                if rng.random() < base * _rate_multiplier(st.get("profile"), t) / peak:
                    times.append(t)
        elif kind == "burst":
            # A batch job submitting `count` requests at a steady pace.
            start, rate, count = float(st["start_s"]), float(st["rate_rps"]), int(st["count"])
            times = [start + i / rate for i in range(count) if start + i / rate < duration]
        else:
            raise ValueError(f"unknown stream kind {kind!r}")
        for i, t in enumerate(times):
            reqs.append(TrafficRequest(
                req_id=f"{st['tenant']}-{st['workload']}-{si}-{i}",
                ts=round(t, 4),
                tenant=st["tenant"],
                workload=st["workload"],
                prompt_tokens=p_tok(),
                max_tokens=max(2, m_tok()),
            ))
    reqs.sort(key=lambda r: r.ts)
    meta = TrafficMeta(name=cfg["name"], start_clock=cfg.get("start_clock", "00:00"),
                       duration_s=duration, source="synthetic", n_requests=len(reqs))
    return meta, reqs


def synthesize_file(config_path: Path) -> tuple[TrafficMeta, list[TrafficRequest]]:
    return synthesize(yaml.safe_load(Path(config_path).read_text()))


# --------------------------------------------------------------------------- #
# Import from a gateway / proxy access log (JSON Lines)
# --------------------------------------------------------------------------- #
def _to_seconds(v: Any) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()


def import_log(
    log_path: Path,
    name: str,
    ts_field: str = "ts",
    tenant_field: str = "department",
    workload_field: str = "workload",
    prompt_field: str = "prompt_tokens",
    max_tokens_field: str = "max_tokens",
    tenant_map: Optional[dict[str, str]] = None,
) -> tuple[TrafficMeta, list[TrafficRequest]]:
    """Read one JSON object per line. ``tenant_map`` maps API keys/users to departments."""
    rows = [json.loads(line) for line in Path(log_path).read_text().splitlines() if line.strip()]
    if not rows:
        raise ValueError("log is empty")
    t0 = min(_to_seconds(r[ts_field]) for r in rows)
    reqs = []
    for i, r in enumerate(rows):
        tenant = str(r.get(tenant_field, "unknown"))
        if tenant_map:
            tenant = tenant_map.get(tenant, tenant)
        reqs.append(TrafficRequest(
            req_id=str(r.get("req_id", f"log-{i}")),
            ts=_to_seconds(r[ts_field]) - t0,
            tenant=tenant,
            workload=str(r.get(workload_field, "default")),
            prompt_tokens=int(r.get(prompt_field, 200)),
            max_tokens=max(2, int(r.get(max_tokens_field, 64))),
        ))
    first = datetime.fromtimestamp(t0)
    meta = TrafficMeta(name=name, start_clock=first.strftime("%H:%M"),
                       duration_s=max(r.ts for r in reqs), source="imported", n_requests=len(reqs))
    return meta, sorted(reqs, key=lambda r: r.ts)
