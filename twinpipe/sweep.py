"""Load sweep: step up concurrency and record how the server responds.

For each request shape and each concurrency level ``c`` we keep exactly ``c``
requests in flight (closed loop) for ``measure_s`` seconds after a warm-up, and
record per-request TTFT/ITL plus server metrics sampled in the background.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

from .client import (
    MetricsSampler,
    auth_headers,
    make_client,
    make_prompt,
    resolve_model,
    stream_completion,
)
from .contracts import RequestSample, Shape, SweepConfig, SweepPoint

Log = Callable[[str], None]


def _pct(values: list[float], q: float) -> float:
    return float(np.percentile(values, q)) if values else float("nan")


def _mean(values: list[Optional[float]]) -> Optional[float]:
    vals = [v for v in values if v is not None]
    return float(np.mean(vals)) if vals else None


async def _run_level(
    client, cfg: SweepConfig, model: str, headers: dict, shape: Shape, c: int,
    sampler: MetricsSampler, rng: random.Random,
) -> tuple[SweepPoint, list[RequestSample]]:
    stop_at = time.perf_counter() + cfg.warmup_s + cfg.measure_s
    measure_from = time.perf_counter() + cfg.warmup_s
    samples: list[RequestSample] = []

    async def worker() -> None:
        while time.perf_counter() < stop_at:
            prompt = make_prompt(shape.prompt_tokens, rng)
            s = await stream_completion(client, cfg.base_url, model, prompt, shape.max_tokens,
                                        headers, shape=shape.name, concurrency=c)
            samples.append(s)

    await asyncio.gather(*(worker() for _ in range(c)))

    # Latency: requests that *started* inside the measurement window.
    measured = [s for s in samples if s.start_t >= measure_from]
    ok = [s for s in measured if s.ok]
    # Throughput: requests that *finished* inside the window (any start time), so the
    # drain after the window does not dilute the rate at high concurrency.
    finished_in = [s for s in samples if s.ok and s.e2e_s is not None
                   and measure_from <= s.start_t + s.e2e_s <= stop_at]
    window = sampler.window(measure_from, stop_at)
    pre = [w.get("preemptions") for w in window if w.get("preemptions") is not None]
    span = max(1e-9, stop_at - measure_from)
    point = SweepPoint(
        shape=shape.name,
        prompt_tokens=float(np.mean([s.prompt_tokens for s in ok if s.prompt_tokens])) if any(
            s.prompt_tokens for s in ok) else float(shape.prompt_tokens),
        max_tokens=shape.max_tokens,
        concurrency=c,
        n_requests=len(measured),
        error_rate=(1 - len(ok) / len(measured)) if measured else 1.0,
        ttft_p50_s=_pct([s.ttft_s for s in ok], 50),
        ttft_p95_s=_pct([s.ttft_s for s in ok], 95),
        itl_p50_s=_pct([s.itl_s for s in ok if s.itl_s is not None], 50),
        itl_p95_s=_pct([s.itl_s for s in ok if s.itl_s is not None], 95),
        e2e_p50_s=_pct([s.e2e_s for s in ok], 50),
        throughput_tok_s=sum(s.completion_tokens or 0 for s in finished_in) / span,
        requests_s=len(finished_in) / span,
        kv_usage_mean=_mean([w.get("kv_usage") for w in window]),
        kv_usage_max=max((w["kv_usage"] for w in window if w.get("kv_usage") is not None), default=None),
        waiting_mean=_mean([w.get("waiting") for w in window]),
        running_mean=_mean([w.get("running") for w in window]),
        preemptions=(pre[-1] - pre[0]) if len(pre) >= 2 else None,
        gpu_util_mean=_mean([w.get("gpu_util") for w in window]),
        gpu_mem_used_gb_max=max((w["gpu_mem_used_gb"] for w in window if w.get("gpu_mem_used_gb")),
                                default=None),
    )
    return point, measured


async def run_sweep(cfg: SweepConfig, out_dir: Path, log: Log = print, seed: int = 7) -> list[SweepPoint]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    headers = auth_headers(cfg.api_key)
    points: list[SweepPoint] = []
    raw: list[dict] = []
    max_c = max(cfg.concurrency_levels)

    async with make_client(cfg.request_timeout_s, max_connections=max_c * 2 + 16) as client:
        model = await resolve_model(client, cfg.base_url, cfg.model, headers)
        log(f"model: {model}")
        sampler = MetricsSampler(client, cfg.base_url, cfg.metrics_interval_s)
        sampler_task = asyncio.create_task(sampler.run())
        try:
            for shape in cfg.shapes:
                for c in sorted(cfg.concurrency_levels):
                    point, measured = await _run_level(client, cfg, model, headers, shape, c, sampler, rng)
                    points.append(point)
                    raw.extend(s.model_dump() for s in measured)
                    log(
                        f"  {shape.name:>8} c={c:<4} n={point.n_requests:<5} "
                        f"TTFT p50={point.ttft_p50_s:6.3f}s p95={point.ttft_p95_s:6.3f}s  "
                        f"ITL p50={point.itl_p50_s * 1000:6.1f}ms  "
                        f"tok/s={point.throughput_tok_s:8.1f}  err={point.error_rate:.1%}"
                    )
                    # Safety guards: stop climbing for this shape before we hurt the server.
                    if point.error_rate > cfg.abort_error_rate:
                        log(f"  stop: error rate {point.error_rate:.1%} > {cfg.abort_error_rate:.0%}")
                        break
                    if point.ttft_p95_s > cfg.abort_ttft_p95_s:
                        log(f"  stop: TTFT p95 {point.ttft_p95_s:.1f}s > {cfg.abort_ttft_p95_s}s")
                        break
                    await asyncio.sleep(0.5)  # let the server drain between levels
        finally:
            sampler.stop()
            await sampler_task

    if not sampler.available:
        log("note: /metrics was not reachable; KV-cache and queue columns are empty")

    pd.DataFrame([p.model_dump() for p in points]).to_csv(out_dir / "sweep_points.csv", index=False)
    pd.DataFrame(raw).to_csv(out_dir / "sweep_requests.csv", index=False)
    (out_dir / "sweep_config.json").write_text(json.dumps(cfg.model_dump(), indent=2))
    return points
