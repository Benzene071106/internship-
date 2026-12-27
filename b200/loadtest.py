#!/usr/bin/env python3
"""Closed-loop load test for a vLLM server, built to use as little CPU as possible.

- Prompts are sent as token IDs, so the server does not tokenise them.
- Every request asks for exactly --max-tokens tokens (ignore_eos + min_tokens).
- Server latency comes from vLLM's /metrics histogram deltas.
- With --stream, also time completions at the client and save per-request samples.
- Each level is marked CPU-limited if the client core is saturated while the
  GPU is not, so that level is excluded from the curves.

Usage:
  python loadtest.py --model Qwen/Qwen3-32B-FP8 --levels 16,64,128,256 \
      --out points.csv --vllm-pid 12345
"""
import argparse
import asyncio
import csv
import json
import math
import os
import random
import re
import sys
from uuid import uuid4
import time
from collections import Counter
from pathlib import Path
from typing import NamedTuple

if __package__:
    from .prefix_cache import PREFIX_CACHE_REASON, has_prefix_reuse, log_offset, window_peak_pct
else:
    from prefix_cache import PREFIX_CACHE_REASON, has_prefix_reuse, log_offset, window_peak_pct

try:
    import psutil
except ImportError:
    psutil = None
try:
    import pynvml
except ImportError:
    pynvml = None

# vLLM metric names changed between versions; the first name found is used.
HIST = {
    "ttft": ["vllm:time_to_first_token_seconds"],
    "itl": ["vllm:inter_token_latency_seconds", "vllm:time_per_output_token_seconds"],
    "e2e": ["vllm:e2e_request_latency_seconds"],
}
GAUGE = {
    "running": ["vllm:num_requests_running"],
    "waiting": ["vllm:num_requests_waiting"],
    "kv": ["vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc"],
}
COUNTER = {
    "preempt": ["vllm:num_preemptions_total", "vllm:num_preemptions"],
    "gen_tokens": ["vllm:generation_tokens_total"],
}
LE = re.compile(r'le="([^"]+)"')


# ---------- /metrics parsing ----------
def parse_metrics(text):
    out = {}
    for line in text.splitlines():
        if not line or line[0] == "#":
            continue
        try:
            head, val = line.rsplit(" ", 1)
            v = float(val)
        except ValueError:
            continue
        if "{" in head:
            name, labels = head.split("{", 1)
            labels = "{" + labels
        else:
            name, labels = head, ""
        out.setdefault(name, []).append((labels, v))
    return out


def scalar(m, names):
    for n in names:
        if n in m:
            return sum(v for _, v in m[n])
    return float("nan")


def hist(m, names):
    for n in names:
        if n + "_count" in m:
            buckets = {}
            for labels, v in m.get(n + "_bucket", []):
                mm = LE.search(labels)
                if not mm:
                    continue
                le = math.inf if mm.group(1) in ("+Inf", "Inf", "inf") else float(mm.group(1))
                buckets[le] = buckets.get(le, 0.0) + v
            return {
                "sum": scalar(m, [n + "_sum"]),
                "count": sum(v for _, v in m[n + "_count"]),
                "buckets": buckets,
            }
    return None


def pick(*vals):
    return next((v for v in vals if not math.isnan(v)), math.nan)


def hist_delta(a, b):
    if not a or not b:
        return None
    return {
        "sum": b["sum"] - a["sum"],
        "count": b["count"] - a["count"],
        "buckets": {k: b["buckets"].get(k, 0.0) - a["buckets"].get(k, 0.0) for k in b["buckets"]},
    }


def hist_mean(h):
    if not h or h["count"] <= 0:
        return float("nan")
    return h["sum"] / h["count"]


def phase_means(start, end):
    means = {}
    for phase in ("queue", "prefill", "decode"):
        name = f"vllm:request_{phase}_time_seconds"
        count = scalar(end, [name + "_count"]) - scalar(start, [name + "_count"])
        seconds = scalar(end, [name + "_sum"]) - scalar(start, [name + "_sum"])
        usable = math.isfinite(count) and count > 0 and math.isfinite(seconds) and seconds >= 0
        means[f"{phase}_time_mean_s"] = seconds / count if usable else None
    return means


def hist_quantile(h, q):
    """Linear interpolation inside the bucket, as Prometheus histogram_quantile does."""
    if not h or h["count"] <= 0:
        return float("nan")
    target = q * h["count"]
    prev_le, prev_c = 0.0, 0.0
    for le, c in sorted(h["buckets"].items()):
        if c >= target:
            if math.isinf(le):
                return prev_le
            if c == prev_c:
                return le
            return prev_le + (le - prev_le) * (target - prev_c) / (c - prev_c)
        prev_le, prev_c = le, c
    return prev_le


async def fetch_metrics(session, base):
    try:
        async with session.get(base + "/metrics", timeout=5) as r:
            if not 200 <= r.status < 300:
                return None
            body = await r.text()
    except Exception:
        # Transport and response-body failures make the snapshot unavailable.
        return None
    return parse_metrics(body)


DRAIN_TIMEOUT_S = 600
ARRIVAL_GRACE_S = 0.5  # A random arrival planned inside the window still counts when it is sent this much late.
KV_CACHE_SIZE = re.compile(r"\bGPU KV cache size:\s*([0-9][0-9,]*)\s+tokens\b")


def parse_kv_cache_tokens(path):
    tokens = None
    with Path(path).open(encoding="utf-8", errors="replace") as log:
        for line in log:
            if match := KV_CACHE_SIZE.search(line):
                tokens = int(match.group(1).replace(",", "")) or None
    return tokens


async def drain_level(session, metrics_base, tasks):
    async def wait_until_idle():
        # Finish the client requests before checking the server queue.
        await asyncio.gather(*tasks)
        while True:
            metrics = await fetch_metrics(session, metrics_base)
            if metrics is not None and all(scalar(metrics, GAUGE[key]) == 0 for key in ("running", "waiting")):
                return metrics
            await asyncio.sleep(1)

    try:
        return await asyncio.wait_for(wait_until_idle(), timeout=DRAIN_TIMEOUT_S)
    except asyncio.TimeoutError:
        return None


def counter_reset(before, after):
    # Check each series separately so increases from other workers cannot hide a reset.
    names = {name for aliases in COUNTER.values() for name in aliases}
    names.update(
        name + suffix
        for aliases in HIST.values()
        for name in aliases
        for suffix in ("_sum", "_count", "_bucket")
    )
    for name in names:
        old = dict(before.get(name, []))
        if any(labels in old and value < old[labels] for labels, value in after.get(name, [])):
            return True
    return False


def invalid_reason(errors, completed, ttft_count, reset, client_cpu, gpu):
    reasons = []
    if completed == 0:
        reasons.append("no completions")
    if errors > 0.01 * (errors + completed):
        reasons.append("error rate > 1%")
    if math.isnan(ttft_count):
        reasons.append("TTFT histogram count missing")
    elif ttft_count == 0:
        reasons.append("zero TTFT histogram count delta")
    if reset or ttft_count < 0:
        reasons.append("negative counter or histogram delta")
    if client_cpu >= 85 and (math.isnan(gpu) or gpu < 80):
        reasons.append("CPU-limited client")
    return "; ".join(reasons)


# ---------- resource sampler ----------
class Sampler:
    """Once a second: vLLM gauges, GPU utilisation, CPU of client and vLLM."""

    def __init__(self, session, base, vllm_pid):
        self.session, self.base = session, base
        self.rows = []
        self.client = psutil.Process(os.getpid()) if psutil else None
        self.vllm = None
        self.cpu_handles = {}
        if psutil and vllm_pid:
            try:
                self.vllm = psutil.Process(vllm_pid)
            except psutil.Error:
                self.vllm = None
        self.gpu = None
        if pynvml:
            try:
                pynvml.nvmlInit()
                self.gpu = pynvml.nvmlDeviceGetHandleByIndex(int(os.environ.get("GPU_INDEX", "0")))
            except Exception:
                self.gpu = None

    def _clock_reasons(self):
        try:
            return pynvml.nvmlDeviceGetCurrentClocksEventReasons(self.gpu)
        except (AttributeError, pynvml.NVMLError_FunctionNotFound):
            return pynvml.nvmlDeviceGetCurrentClocksThrottleReasons(self.gpu)

    def _vllm_cpu(self):
        if not self.vllm:
            return float("nan")
        total = 0.0
        try:
            processes = [self.vllm] + self.vllm.children(recursive=True)
            # cpu_percent stores the previous reading on the Process instance.
            # psutil Process equality includes creation time, guarding PID reuse.
            self.cpu_handles = {p: self.cpu_handles.get(p, p) for p in processes}
            for p in self.cpu_handles.values():
                try:
                    total += p.cpu_percent(None)
                except psutil.Error:
                    pass
        except psutil.Error:
            return float("nan")
        return total

    async def run(self, stop):
        if self.client:
            self.client.cpu_percent(None)
        self._vllm_cpu()
        while not stop.is_set():
            await asyncio.sleep(1.0)
            row = {"t": time.perf_counter()}
            if self.gpu:
                try:
                    row["gpu_util"] = pynvml.nvmlDeviceGetUtilizationRates(self.gpu).gpu
                    row["gpu_mem_gb"] = pynvml.nvmlDeviceGetMemoryInfo(self.gpu).used / 1e9
                    row["gpu_temp_c"] = pynvml.nvmlDeviceGetTemperature(self.gpu, pynvml.NVML_TEMPERATURE_GPU)
                except Exception:
                    pass
                try:
                    row["gpu_clock_mhz"] = pynvml.nvmlDeviceGetClockInfo(self.gpu, pynvml.NVML_CLOCK_SM)
                except pynvml.NVMLError:
                    pass
                try:
                    row["gpu_power_w"] = pynvml.nvmlDeviceGetPowerUsage(self.gpu) / 1000
                except pynvml.NVMLError:
                    pass
                try:
                    row["gpu_mem_clock_mhz"] = pynvml.nvmlDeviceGetClockInfo(self.gpu, pynvml.NVML_CLOCK_MEM)
                except pynvml.NVMLError:
                    pass
                try:
                    row["gpu_clock_reasons"] = self._clock_reasons()
                except (AttributeError, pynvml.NVMLError):
                    pass
            try:
                m = await fetch_metrics(self.session, self.base)
                if m is not None:
                    for k, names in GAUGE.items():
                        row[k] = scalar(m, names)
            except Exception:
                pass
            row["client_cpu"] = self.client.cpu_percent(None) if self.client else float("nan")
            row["vllm_cpu"] = self._vllm_cpu()
            self.rows.append(row)

    def window(self, t0, t1):
        sel = [r for r in self.rows if t0 <= r["t"] <= t1]

        def values(k):
            return [r[k] for r in sel if k in r and not math.isnan(r[k])]

        def avg(k):
            v = values(k)
            return sum(v) / len(v) if v else math.nan

        def mx(k):
            return max(values(k), default=math.nan)

        clock_reasons = Counter(r["gpu_clock_reasons"] for r in sel if "gpu_clock_reasons" in r)
        event_mask = 0
        for mask in clock_reasons:
            event_mask |= mask
        return {
            "running_avg": avg("running"), "waiting_avg": avg("waiting"),
            "kv_avg": avg("kv"), "kv_max": mx("kv"),
            "gpu_util_avg": avg("gpu_util"), "gpu_mem_gb": mx("gpu_mem_gb"),
            "gpu_clock_avg": avg("gpu_clock_mhz"),
            "gpu_clock_min": min(values("gpu_clock_mhz"), default=math.nan),
            "gpu_power_w_avg": avg("gpu_power_w"), "gpu_temp_max": mx("gpu_temp_c"),
            "gpu_clocks_event_reasons": hex(event_mask) if clock_reasons else "",
            "gpu_mem_clock_avg": avg("gpu_mem_clock_mhz"),
            "gpu_clock_reason_samples": sum(clock_reasons.values()),
            "gpu_clock_reasons": json.dumps({hex(mask): n for mask, n in sorted(clock_reasons.items())}),
            "client_cpu_avg": avg("client_cpu"), "vllm_cpu_avg": avg("vllm_cpu"),
        }


# ---------- load ----------
def make_prompt_pool(n, length, seed, lo, hi):
    rnd = random.Random(seed)
    return [[rnd.randint(lo, hi) for _ in range(length)] for _ in range(n)]


class RequestResult(NamedTuple):
    start_t: float
    end_t: float
    ok: bool
    completion_tokens: int | None = None
    ttft_s: float | None = None
    itl_s: float | None = None
    text_chunks: int = 0
    trace_id: str | None = None


REQUEST_FIELDS = (
    "concurrency", "request_id", "started_s", "finished_s", "in_measurement_window",
    "ok", "completion_tokens", "ttft_s", "itl_s", "text_chunks", "trace_id",
    "started_in_measurement_window",
)


def request_csv(out):
    return os.path.splitext(out)[0] + "_requests.csv"


class CompletionStreamError(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


async def read_completion_stream(content, start):
    first = last = tokens = None
    chunks = 0
    saw_choice = saw_empty_text = saw_usage = False
    async for line in content:
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            if first is None:
                reason = ("stream_empty_text" if saw_empty_text else "stream_nontext_choice" if saw_choice
                          else "stream_usage_without_text" if saw_usage else "stream_done_before_text")
                raise CompletionStreamError(reason, "completion stream contained no generated text")
            itl = (last - first) / (tokens - 1) if tokens and tokens > 1 and chunks > 1 else None
            return tokens, first - start, itl, chunks
        event = json.loads(data)
        if not isinstance(event, dict):
            raise CompletionStreamError("malformed_sse_event", "completion stream event must be an object")
        if "error" in event:
            raise CompletionStreamError("stream_upstream_error", "completion stream returned an error")
        usage = event.get("usage")
        if usage is not None:
            if not isinstance(usage, dict):
                raise CompletionStreamError("malformed_sse_event", "completion stream usage must be an object")
            saw_usage = True
            count = usage.get("completion_tokens")
            if count is not None:
                try:
                    tokens = int(count)
                except (ValueError, TypeError, OverflowError) as exc:
                    raise CompletionStreamError("malformed_sse_event", "invalid completion token count") from exc
        choices = event.get("choices")
        if choices is None:
            continue
        if not isinstance(choices, list):
            raise CompletionStreamError("malformed_sse_event", "completion stream choices must be an array")
        generated = False
        for choice in choices:
            if not isinstance(choice, dict):
                raise CompletionStreamError("malformed_sse_event", "completion choice must be an object")
            saw_choice = True
            value = choice.get("text")
            if value is not None and not isinstance(value, str):
                raise CompletionStreamError("malformed_sse_event", "completion choice text must be a string")
            saw_empty_text |= value == ""
            generated |= bool(value)
        if generated:
            last = time.perf_counter()
            if first is None:
                first = last
            chunks += 1
    raise CompletionStreamError("stream_missing_done", "completion stream ended before [DONE]")


def poisson_schedule(rate, duration, seed):
    rng = random.Random(seed)
    offset = rng.expovariate(rate)
    while offset < duration:
        yield offset, rng.getrandbits(64)
        offset += rng.expovariate(rate)


async def worker(session, url, model, pool, args, stop_at, results, rnd, lo, hi, *, once=False):
    while time.perf_counter() < stop_at:
        base = pool[rnd.randrange(len(pool))]
        # A fresh random first token breaks prefix-cache reuse cheaply.
        prompt = [rnd.randint(lo, hi)] + base[1:]
        body = {
            "model": model, "prompt": prompt,
            "max_tokens": args.max_tokens, "min_tokens": args.max_tokens,
            "ignore_eos": True, "temperature": 0.0, "stream": args.stream,
            "cache_salt": args.cache_salt,
        }
        if args.stream:
            body["stream_options"] = {"include_usage": True}
        t0 = time.perf_counter()
        if t0 >= stop_at:
            break
        try:
            async with session.post(url, json=body) as r:
                if r.status != 200:
                    await r.read()
                    result = RequestResult(t0, time.perf_counter(), False)
                elif args.stream:
                    tokens, ttft, itl, chunks = await read_completion_stream(r.content, t0)
                    result = RequestResult(t0, time.perf_counter(), True, tokens, ttft, itl, chunks,
                                           r.headers.get("X-Trace-Id"))
                else:
                    data = await r.json(content_type=None)
                    tokens = int(data.get("usage", {}).get("completion_tokens", 0))
                    result = RequestResult(t0, time.perf_counter(), True, tokens)
        except Exception:
            result = RequestResult(t0, time.perf_counter(), False)
        results.append(result)
        if once:
            return


def write_request_rows(out, level, results, start, end, *, arrival_end=None):
    if arrival_end is None:
        arrival_end = end
    with open(request_csv(out), "a", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        for request_id, sample in enumerate(results, start=1):
            writer.writerow((
                level, request_id, sample.start_t - start, sample.end_t - start,
                start <= sample.end_t <= end, sample.ok, sample.completion_tokens,
                sample.ttft_s, sample.itl_s, sample.text_chunks, sample.trace_id,
                start <= sample.start_t < arrival_end,
            ))


async def run_level(session, base, model, pool, args, level, sampler, lo, hi):
    url = base + "/v1/completions"
    metrics_base = getattr(args, "metrics_base", None) or base
    read_cpu = None
    if gateway_pid := getattr(args, "profile_gateway_pid", None):
        from bench.b200_gateway_results import cpu_snapshot
        read_cpu = lambda: cpu_snapshot(gateway_pid, args.vllm_pid)
    results = []
    rnd = random.Random(args.seed + level)

    planned = 0

    async def dispatch(deadline, duration, seed):
        nonlocal planned
        start = deadline - duration
        pending = []
        planned = 0
        try:
            for offset, prompt_seed in poisson_schedule(args.rate, duration, seed):
                planned += 1
                await asyncio.sleep(max(0, start + offset - time.perf_counter()))
                pending.append(asyncio.create_task(worker(
                    session, url, model, pool, args, deadline + ARRIVAL_GRACE_S, results,
                    random.Random(prompt_seed), lo, hi, once=True)))
            await asyncio.gather(*pending)
        finally:
            for task in pending:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    def start_workers(deadline, duration, seed):
        if getattr(args, "rate", None):
            return [asyncio.create_task(dispatch(deadline, duration, seed))]
        return [asyncio.create_task(worker(session, url, model, pool, args, deadline, results, rnd, lo, hi))
                for _ in range(level)]

    # vLLM histograms are instance-wide. On an exclusive server, idle snapshots
    # isolate the measurement requests from warmup and previous-level completions.
    warmup_end = time.perf_counter() + args.warmup
    warmup_tasks = start_workers(warmup_end, args.warmup, args.seed + 1)
    await asyncio.sleep(max(0.0, warmup_end - time.perf_counter()))
    idle_before = await drain_level(session, metrics_base, warmup_tasks)
    m0 = idle_before if idle_before is not None else await fetch_metrics(session, metrics_base) or {}
    cpu_start = read_cpu() if read_cpu else None

    cache_log = getattr(args, "vllm_log", None)
    cache_start = log_offset(cache_log)
    t_meas = time.perf_counter()
    t_end = t_meas + args.duration
    arrival_end = t_end + (ARRIVAL_GRACE_S if getattr(args, "rate", None) else 0)
    tasks = start_workers(t_end, args.duration, args.seed)
    await asyncio.sleep(max(0.0, t_end - time.perf_counter()))
    m1 = await fetch_metrics(session, metrics_base) or {}
    t_end_real = time.perf_counter()
    cache_end = log_offset(cache_log)
    cpu_end = read_cpu() if read_cpu else None
    idle_after = await drain_level(session, metrics_base, tasks)
    drained = idle_after is not None

    if args.stream:
        write_request_rows(args.out, level, results, t_meas, t_end_real, arrival_end=arrival_end)
    throughput_samples = [r for r in results if t_meas <= r.end_t <= t_end_real and r.ok]
    cohort = [r for r in results if t_meas <= r.start_t < arrival_end]
    ok = [r for r in cohort if r.ok]
    win = t_end_real - t_meas
    lat = sorted(r.end_t - r.start_t for r in ok)
    ttft_client = sorted(r.ttft_s for r in ok if r.ttft_s is not None)
    itl_client = sorted(r.itl_s for r in ok if r.itl_s is not None)

    def pct(v, q):
        return v[math.ceil(q * len(v)) - 1] if v else math.nan

    h = {
        k: hist_delta(hist(m0, names), hist(idle_after, names))
        if idle_before is not None and idle_after is not None else None
        for k, names in HIST.items()
    }
    # A mismatched completion count can expose unrelated traffic or failed
    # requests. The native histograms cannot attribute or remove those samples.
    histogram_cohort_ok = (idle_before is not None and idle_after is not None
                           and h["e2e"] is not None and h["e2e"]["count"] == len(ok))
    if not histogram_cohort_ok:
        h = dict.fromkeys(HIST)
    gen0, gen1 = scalar(m0, COUNTER["gen_tokens"]), scalar(m1, COUNTER["gen_tokens"])
    pre0, pre1 = scalar(m0, COUNTER["preempt"]), scalar(m1, COUNTER["preempt"])
    res = sampler.window(t_meas, t_end_real)
    ttft_count = len(ttft_client) if args.stream else (h["ttft"]["count"] if h["ttft"] else math.nan)
    reset = counter_reset(m0, m1) or (drained and counter_reset(m1, idle_after)) or any(
        delta is not None and any(v < 0 for v in (delta["sum"], delta["count"], *delta["buckets"].values()))
        for delta in h.values()
    )
    errors = len(cohort) - len(ok)
    reason = invalid_reason(errors, len(ok), ttft_count, reset, res["client_cpu_avg"], res["gpu_util_avg"])
    if getattr(args, "rate", None) and len(cohort) != planned:
        reason = "; ".join(filter(None, ("incomplete arrival schedule", reason)))
    if idle_before is None:
        reason = "; ".join(filter(None, ("warmup not drained", reason)))
    if args.stream and not ttft_client:
        reason = reason.replace("TTFT histogram count delta", "client TTFT samples")
    capacity = getattr(args, "kv_capacity_seqs", None)
    beyond_capacity = level > capacity if capacity is not None else None

    point = {
        "concurrency": level,
        "window_s": round(win, 2),
        "completed": len(ok),
        "errors": errors,
        "drained": drained,
        "histogram_cohort_ok": histogram_cohort_ok,
        "req_per_s": len(throughput_samples) / win if win > 0 else math.nan,
        "out_tok_per_s_client": sum(r.completion_tokens or 0 for r in throughput_samples) / win if win > 0 else math.nan,
        "out_tok_per_s_server": (gen1 - gen0) / win if win > 0 and not math.isnan(gen0) else float("nan"),
        "ttft_mean_s": hist_mean(h["ttft"]), "ttft_p50_s": hist_quantile(h["ttft"], 0.5),
        "ttft_p95_s": hist_quantile(h["ttft"], 0.95),
        "itl_mean_s": hist_mean(h["itl"]), "itl_p50_s": hist_quantile(h["itl"], 0.5),
        "itl_p95_s": hist_quantile(h["itl"], 0.95),
        "e2e_p50_s_server": hist_quantile(h["e2e"], 0.5), "e2e_p95_s_server": hist_quantile(h["e2e"], 0.95),
        "e2e_p50_s_client": pct(lat, 0.5), "e2e_p95_s_client": pct(lat, 0.95),
        "kv_capacity_seqs": capacity,
        "beyond_kv_capacity": beyond_capacity,
        "preemptions": pre1 - pre0,
        **phase_means(m0, m1),
        **res,
    }
    if args.stream:
        point.update(
            stream=True,
            ttft_p50_s_client=pct(ttft_client, 0.5), ttft_p95_s_client=pct(ttft_client, 0.95),
            itl_p50_s_client=pct(itl_client, 0.5), itl_p95_s_client=pct(itl_client, 0.95),
            ttft_samples_client=len(ttft_client), itl_samples_client=len(itl_client),
        )
    if read_cpu:
        elapsed = cpu_end["t"] - cpu_start["t"]
        for process in ("gateway", "vllm"):
            counter = f"{process}_cpu_s"
            point[f"{process}_cpu_pct"] = 100 * (cpu_end[counter] - cpu_start[counter]) / elapsed
    peak = window_peak_pct(cache_log, cache_start, cache_end)
    if has_prefix_reuse(peak):
        reason = "; ".join(filter(None, (reason, PREFIX_CACHE_REASON)))
    point["prefix_cache_hit_peak_pct"] = peak
    point["valid"] = not reason
    point["invalid_reason"] = reason
    point["status"] = "complete"
    return point


def knee_hint(points):
    """First level where doubling load adds <10% throughput or p95 TTFT is 3x the lowest level's."""
    pts = [p for p in points if p["valid"] and not p.get("beyond_kv_capacity")]
    if len(pts) < 2:
        return None
    ttft_key = "ttft_p95_s_client" if pts[0].get("stream") else "ttft_p95_s"
    base_ttft = pts[0][ttft_key]
    for prev, cur in zip(pts, pts[1:]):
        current = pick(cur["out_tok_per_s_server"], cur["out_tok_per_s_client"])
        previous = pick(prev["out_tok_per_s_server"], prev["out_tok_per_s_client"])
        gain = current / max(previous, 1e-9) - 1
        load_ratio = cur["concurrency"] / prev["concurrency"]
        if (gain < 0.10 * math.log2(load_ratio)) or (
                not math.isnan(base_ttft) and cur[ttft_key] > 3 * base_ttft):
            return prev["concurrency"], cur["concurrency"]
    return None


def fmt(v, d=2):
    if isinstance(v, float):
        return "-" if math.isnan(v) else f"{v:.{d}f}"
    return str(v).encode("ascii", "backslashreplace").decode("ascii")


def client_p95(point, key, digits):
    from bench.gateway_results import MIN_P95_REQUESTS

    sample_fields = {"ttft_p95_s_client": "ttft_samples_client",
                     "itl_p95_s_client": "itl_samples_client", "e2e_p95_s_client": "completed"}
    if point.get(sample_fields[key], 0) < MIN_P95_REQUESTS:
        return "low n"
    return fmt(point[key], digits)


def print_table(points, model, load_mode="closed-loop"):
    load = "arrival_rate_req_per_s" if load_mode == "open-loop" else "concurrency"
    cols = [(load, 2 if load_mode == "open-loop" else 0), ("out_tok_per_s_server", 0),
            ("req_per_s", 2), ("e2e_p95_s_client", 2), ("kv_max", 2), ("waiting_avg", 1),
            ("kv_capacity_seqs", 1), ("beyond_kv_capacity", 0), ("preemptions", 0),
            ("gpu_util_avg", 0), ("client_cpu_avg", 0), ("invalid_reason", 0)]
    if points and points[0].get("stream"):
        cols[3:3] = [("ttft_p95_s_client", 3), ("itl_p95_s_client", 4)]
    print(f"\n### {model} ({load_mode})\n")
    print("| " + " | ".join(c for c, _ in cols) + " |")
    print("|" + "---|" * len(cols))
    for p in points:
        cells = []
        for key, digits in cols:
            if key.endswith("_p95_s_client"):
                cells.append(client_p95(p, key, digits))
            elif key == "invalid_reason":
                cells.append(fmt(p[key] or "ok"))
            else:
                cells.append(fmt(p[key], digits))
        print("| " + " | ".join(cells) + " |")
    if load_mode == "open-loop":
        return None
    k = knee_hint(points)
    print("\nKnee hint: " + (f"between {k[0]} and {k[1]} concurrent requests" if k
                             else "not reached in this range (try higher levels or a bigger model)"))
    return k


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def parse_args(argv=None):
    ap = ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--metrics-base", help="scrape vLLM directly when requests go through a gateway")
    ap.add_argument("--profile-gateway-pid", type=int, help="sample gateway and vLLM process groups in /proc")
    ap.add_argument("--model", required=True)
    ap.add_argument("--levels", default="16,64,128,256")
    ap.add_argument("--prompt-len", type=int, default=512)
    ap.add_argument("--max-tokens", type=int, default=128)
    ap.add_argument("--warmup", type=float, default=15)
    ap.add_argument("--duration", type=float, default=60)
    ap.add_argument("--rate", type=float, help="open-loop Poisson arrivals per second")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--cache-salt", default=uuid4().hex, help="vLLM prefix-cache namespace for this process")
    ap.add_argument("--token-lo", type=int, default=1000, help="lowest token id used in prompts")
    ap.add_argument("--token-hi", type=int, default=30000, help="highest token id used in prompts")
    ap.add_argument("--vllm-pid", type=int, default=0)
    ap.add_argument("--vllm-log", type=Path, help="vLLM startup log containing the KV-cache token count")
    ap.add_argument("--previous-not-drained", action="store_true",
                    help="mark the first level invalid after an earlier process timed out draining")
    ap.add_argument("--out", default="points.csv")
    ap.add_argument("--stream", action="store_true", help="record per-request client TTFT and ITL")
    args = ap.parse_args(argv)
    try:
        args.levels = [int(x) for x in args.levels.split(",")]
    except ValueError:
        ap.error("--levels must be comma-separated integers")
    if args.levels[0] <= 0 or args.levels != sorted(set(args.levels)):
        ap.error("--levels must be positive, unique, and ascending")
    if any(not math.isfinite(t) or t <= 0 for t in (args.warmup, args.duration)):
        ap.error("--warmup and --duration must be finite and positive")
    if args.rate is not None and (not math.isfinite(args.rate) or args.rate <= 0):
        ap.error("--rate must be finite and positive")
    if args.token_lo < 0 or args.token_lo >= args.token_hi:
        ap.error("--token-lo must be nonnegative and below --token-hi")
    if args.profile_gateway_pid is not None and min(args.profile_gateway_pid, args.vllm_pid) <= 0:
        ap.error("process profiling requires positive gateway and vLLM PIDs")
    if not args.cache_salt.strip():
        ap.error("--cache-salt must not be empty")
    if min(args.prompt_len, args.max_tokens) <= 0:
        ap.error("--prompt-len and --max-tokens must be positive")
    return args


async def main(args):
    import aiohttp

    tokens = parse_kv_cache_tokens(args.vllm_log) if args.vllm_log else None
    args.kv_capacity_seqs = tokens / (args.prompt_len + args.max_tokens) if tokens else None
    if args.vllm_log and tokens is None:
        print(f"KV capacity unavailable in {args.vllm_log}", file=sys.stderr, flush=True)
    if args.stream:
        with open(request_csv(args.out), "w", newline="", encoding="utf-8") as file:
            csv.writer(file).writerow(REQUEST_FIELDS)
    pool = make_prompt_pool(64, args.prompt_len, args.seed, args.token_lo, args.token_hi)
    conn = aiohttp.TCPConnector(limit=0 if getattr(args, "rate", None) else max(args.levels) + 8, ttl_dns_cache=300)
    rate = getattr(args, "rate", None)
    load_mode = "open-loop" if rate is not None else "closed-loop"
    timeout = aiohttp.ClientTimeout(total=600)
    key = os.environ.get("OPS_API_KEY")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    async with aiohttp.ClientSession(connector=conn, timeout=timeout, headers=headers) as session:
        sampler = Sampler(session, args.metrics_base or args.base, args.vllm_pid)
        stop = asyncio.Event()
        stask = asyncio.create_task(sampler.run(stop))
        points = []
        previous_drained = not args.previous_not_drained
        for lv in args.levels:
            load_label = f"{rate:g} req/s" if rate is not None else f"level {lv}"
            print(f"{load_mode} {load_label}: warmup {args.warmup:.0f}s + measure {args.duration:.0f}s ...", flush=True)
            p = await run_level(session, args.base, args.model, pool, args, lv, sampler,
                                args.token_lo, args.token_hi)
            if not previous_drained:
                p["invalid_reason"] = "; ".join(filter(None, ("not drained", p["invalid_reason"])))
                p["valid"] = False
            previous_drained = p["drained"]
            if not previous_drained:
                print(f"  drain timed out after {DRAIN_TIMEOUT_S}s at level {lv}", flush=True)
            p.update({"model": args.model, "prompt_len": args.prompt_len, "max_tokens": args.max_tokens,
                      "load_mode": load_mode, "arrival_rate_req_per_s": rate, "seed": args.seed,
                      "cache_salt": args.cache_salt})
            points.append(p)
            ttft = client_p95(p, "ttft_p95_s_client", 3) if p.get("stream") else "unavailable without streaming"
            print(f"  done: {p['completed']} ok, {p['errors']} errors, "
                  f"{fmt(p['out_tok_per_s_server'], 0)} tok/s, client TTFT p95 (s) {ttft}, "
                  f"client CPU {fmt(p['client_cpu_avg'], 0)}%, GPU {fmt(p['gpu_util_avg'], 0)}% "
                  f"{p['invalid_reason']}", flush=True)
            if p["completed"] == 0 and not p.get("beyond_kv_capacity"):
                print(f"  stopping after level {lv}: no completions", flush=True)
                break
        stop.set()
        await stask

    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(points[0].keys()))
        w.writeheader()
        w.writerows(points)
    k = print_table(points, args.model, load_mode)
    with open(os.path.splitext(args.out)[0] + "_summary.json", "w", encoding="utf-8") as f:
        json.dump({"model": args.model, "load_mode": load_mode, "arrival_rate_req_per_s": rate,
                   "seed": args.seed, "cache_salt": args.cache_salt, "knee_between": k, "points": points}, f, indent=2, default=str)
    return 0 if all(p["valid"] for p in points) else 2


if __name__ == "__main__":
    args = parse_args()
    try:
        import uvloop
    except ImportError:
        pass
    else:
        uvloop.install()
    try:
        sys.exit(asyncio.run(main(args)))
    except KeyboardInterrupt:
        sys.exit(1)
