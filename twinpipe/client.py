"""Talking to an OpenAI-compatible server (vLLM or the mock) and reading its metrics."""
from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass, field
from typing import Optional

import httpx

from .contracts import RequestSample

# Small vocabulary for prompts. Every prompt starts with a random tag so that
# vLLM's prefix cache cannot reuse earlier prompts and make TTFT look too good.
_WORDS = (
    "system network kernel memory process thread packet router switch cache "
    "compiler parser token buffer socket schedule queue latency storage "
    "student campus exam lecture library semester project server cluster"
).split()


def make_prompt(n_tokens: int, rng: random.Random) -> str:
    tag = f"[{rng.getrandbits(48):012x}]"
    body = " ".join(rng.choice(_WORDS) for _ in range(max(1, n_tokens - 1)))
    return f"{tag} {body}"


def make_client(timeout_s: float, max_connections: int = 2048) -> httpx.AsyncClient:
    # httpx defaults to 100 connections, which would silently cap concurrency.
    limits = httpx.Limits(max_connections=max_connections, max_keepalive_connections=max_connections)
    return httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=10.0), limits=limits)


async def resolve_model(client: httpx.AsyncClient, base_url: str, model: Optional[str], headers: dict) -> str:
    if model:
        return model
    r = await client.get(f"{base_url}/v1/models", headers=headers)
    r.raise_for_status()
    return r.json()["data"][0]["id"]


def auth_headers(api_key: Optional[str]) -> dict:
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


async def stream_completion(
    client: httpx.AsyncClient,
    base_url: str,
    model: str,
    prompt: str,
    max_tokens: int,
    headers: dict,
    shape: str = "",
    concurrency: int = 0,
) -> RequestSample:
    """Send one streaming completion and time it.

    TTFT = time to the first non-empty text chunk.
    ITL  = (last token time - first token time) / (completion_tokens - 1).
    Using the server's usage count keeps ITL right even when vLLM packs several
    tokens into one chunk.
    """
    payload = {
        "model": model,
        "prompt": prompt,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        "ignore_eos": True,  # vLLM extension: always generate max_tokens
        "temperature": 0.0,
    }
    t0 = time.perf_counter()
    first: Optional[float] = None
    last: Optional[float] = None
    chunks = 0
    usage: dict = {}
    try:
        async with client.stream("POST", f"{base_url}/v1/completions", json=payload, headers=headers) as r:
            if r.status_code != 200:
                body = (await r.aread()).decode(errors="replace")[:200]
                return RequestSample(shape=shape, concurrency=concurrency, ok=False,
                                     error=f"http {r.status_code}: {body}", start_t=t0)
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                obj = json.loads(data)
                if obj.get("usage"):
                    usage = obj["usage"]
                for ch in obj.get("choices") or []:
                    if ch.get("text"):
                        now = time.perf_counter()
                        chunks += 1
                        if first is None:
                            first = now
                        last = now
    except Exception as exc:  # network errors, timeouts
        return RequestSample(shape=shape, concurrency=concurrency, ok=False,
                             error=type(exc).__name__, start_t=t0)

    end = time.perf_counter()
    if first is None:
        return RequestSample(shape=shape, concurrency=concurrency, ok=False,
                             error="no tokens", start_t=t0)
    ctoks = int(usage.get("completion_tokens") or chunks)
    itl = (last - first) / (ctoks - 1) if ctoks > 1 and last is not None else None
    return RequestSample(
        shape=shape,
        concurrency=concurrency,
        ok=True,
        start_t=t0,
        ttft_s=first - t0,
        itl_s=itl,
        e2e_s=end - t0,
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=ctoks,
    )


# --------------------------------------------------------------------------- #
# Prometheus /metrics scraping
# --------------------------------------------------------------------------- #
_METRIC_ALIASES = {
    "running": ["vllm:num_requests_running"],
    "waiting": ["vllm:num_requests_waiting"],
    "kv_usage": ["vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc"],
    "preemptions": ["vllm:num_preemptions_total", "vllm:num_preemptions"],
}


def parse_prometheus(text: str) -> dict[str, float]:
    """Sum every series of each metric name (labels are ignored)."""
    out: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name_part, _, value = line.rpartition(" ")
        name = name_part.split("{", 1)[0].strip()
        try:
            out[name] = out.get(name, 0.0) + float(value)
        except ValueError:
            continue
    return out


def pick(metrics: dict[str, float], key: str) -> Optional[float]:
    for alias in _METRIC_ALIASES[key]:
        if alias in metrics:
            return metrics[alias]
    return None


@dataclass
class MetricsSampler:
    """Polls /metrics (and the GPU, if pynvml is installed) in the background."""

    client: httpx.AsyncClient
    base_url: str
    interval_s: float = 0.5
    samples: list[dict] = field(default_factory=list)
    _stop: asyncio.Event = field(default_factory=asyncio.Event)
    available: bool = True

    async def run(self) -> None:
        nvml = _Nvml()
        while not self._stop.is_set():
            row: dict = {"t": time.perf_counter()}
            try:
                r = await self.client.get(f"{self.base_url}/metrics", timeout=5.0)
                if r.status_code == 200:
                    m = parse_prometheus(r.text)
                    for key in _METRIC_ALIASES:
                        row[key] = pick(m, key)
                else:
                    self.available = False
            except Exception:
                self.available = False
            row.update(nvml.read())
            self.samples.append(row)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop.set()

    def window(self, t_from: float, t_to: float) -> list[dict]:
        return [s for s in self.samples if t_from <= s["t"] <= t_to]


class _Nvml:
    """Optional GPU readings through pynvml. Needs no root; silently off if missing."""

    def __init__(self) -> None:
        self.handle = None
        try:
            import pynvml  # type: ignore

            pynvml.nvmlInit()
            self.nv = pynvml
            self.handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        except Exception:
            self.handle = None

    def read(self) -> dict:
        if self.handle is None:
            return {}
        try:
            util = self.nv.nvmlDeviceGetUtilizationRates(self.handle)
            mem = self.nv.nvmlDeviceGetMemoryInfo(self.handle)
            return {"gpu_util": float(util.gpu), "gpu_mem_used_gb": mem.used / 1e9}
        except Exception:
            return {}
