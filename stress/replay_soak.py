"""Replay an entire synthetic day into the local mock and gateway."""
import asyncio
import os
from pathlib import Path
from statistics import median

from replay.driver import run_replay
from replay.plan import Arrival
from twinpipe.burstgpt import BurstGPTRow
from stress.gateway_stress import RSS_MIB_LIMIT, gateway, resources
from stress.mock_vllm import app, serve


async def run_day(out, full):
    duration = 480 if full else 3
    compression = 86400 / duration
    spacing = 60 if full else 3600
    arrivals = [Arrival(i, ts / compression, BurstGPTRow(ts, "ChatGPT", 16, 8, 24, "API log", "ChatGPT-API log"))
                for i, ts in enumerate(range(0, 86400, spacing))]
    samples = []
    async def monitor():
        while True:
            if (data := resources(os.getpid())) is not None:
                samples.append(data["rss_mib"])
            await asyncio.sleep(0.2 if not full else 1)
    async with serve(app()) as upstream, gateway(out / "gateway", upstream) as (base, _):
        task = asyncio.create_task(monitor())
        try:
            result = await run_replay(arrivals, duration, base, out / "capture",
                                      trace_window={"compression": compression, "synthetic_day_s": 86400})
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    size = min(30, max(1, len(samples) // 3))
    growth = median(samples[-size:]) - median(samples[:size]) if samples else None
    return {"source": "synthetic", "compression": compression, "counts": result["counts"],
            "rss_samples_mib": samples, "growth_mib": growth,
            "memory_flat": None if growth is None else growth <= RSS_MIB_LIMIT}
