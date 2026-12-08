#!/usr/bin/env python3
"""Closed-loop load test for a vLLM server, built to use as little CPU as possible.

- Prompts are sent as token IDs, so the server does not tokenise them.
- Every request asks for exactly --max-tokens tokens (ignore_eos + min_tokens).
- No streaming: TTFT, ITL and end-to-end latency are read from vLLM's own
  /metrics histograms, as the difference before and after each level.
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
import time

import aiohttp

try:
    import uvloop
    uvloop.install()
except ImportError:
    pass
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
                "sum": sum(v for _, v in m.get(n + "_sum", [])),
                "count": sum(v for _, v in m[n + "_count"]),
                "buckets": buckets,
            }
    return None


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
    async with session.get(base + "/metrics") as r:
        return parse_metrics(await r.text())


# ---------- resource sampler ----------
class Sampler:
    """Once a second: vLLM gauges, GPU utilisation, CPU of client and vLLM."""

    def __init__(self, session, base, vllm_pid):
        self.session, self.base = session, base
        self.rows = []
        self.client = psutil.Process(os.getpid()) if psutil else None
        self.vllm = None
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

    def _vllm_cpu(self):
        if not self.vllm:
            return float("nan")
        total = 0.0
        try:
            for p in [self.vllm] + self.vllm.children(recursive=True):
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
            try:
                m = await fetch_metrics(self.session, self.base)
                for k, names in GAUGE.items():
                    row[k] = scalar(m, names)
            except Exception:
                pass
            if self.gpu:
                try:
                    row["gpu_util"] = pynvml.nvmlDeviceGetUtilizationRates(self.gpu).gpu
                    row["gpu_mem_gb"] = pynvml.nvmlDeviceGetMemoryInfo(self.gpu).used / 1e9
                    row["gpu_clock_mhz"] = pynvml.nvmlDeviceGetClockInfo(self.gpu, pynvml.NVML_CLOCK_SM)
                    row["gpu_temp_c"] = pynvml.nvmlDeviceGetTemperature(self.gpu, pynvml.NVML_TEMPERATURE_GPU)
                except Exception:
                    pass
            row["client_cpu"] = self.client.cpu_percent(None) if self.client else float("nan")
            row["vllm_cpu"] = self._vllm_cpu()
            self.rows.append(row)

    def window(self, t0, t1):
        sel = [r for r in self.rows if t0 <= r["t"] <= t1]

        def avg(k):
            v = [r[k] for r in sel if k in r and not math.isnan(r[k])]
            return sum(v) / len(v) if v else float("nan")

        def mx(k):
            v = [r[k] for r in sel if k in r and not math.isnan(r[k])]
            return max(v) if v else float("nan")

        return {
            "running_avg": avg("running"), "waiting_avg": avg("waiting"),
            "kv_avg": avg("kv"), "kv_max": mx("kv"),
            "gpu_util_avg": avg("gpu_util"), "gpu_mem_gb": mx("gpu_mem_gb"),
            "gpu_clock_avg": avg("gpu_clock_mhz"), "gpu_temp_max": mx("gpu_temp_c"),
            "client_cpu_avg": avg("client_cpu"), "vllm_cpu_avg": avg("vllm_cpu"),
        }


# ---------- load ----------
def make_prompt_pool(n, length, seed, lo, hi):
    rnd = random.Random(seed)
    return [[rnd.randint(lo, hi) for _ in range(length)] for _ in range(n)]


async def worker(session, url, model, pool, args, stop_at, results, rnd, lo, hi):
    while time.perf_counter() < stop_at:
        base = pool[rnd.randrange(len(pool))]
        # A fresh random first token breaks prefix-cache reuse cheaply.
        prompt = [rnd.randint(lo, hi)] + base[1:]
        body = {
            "model": model, "prompt": prompt,
            "max_tokens": args.max_tokens, "min_tokens": args.max_tokens,
            "ignore_eos": True, "temperature": 0.0, "stream": False,
        }
        t0 = time.perf_counter()
        ok, ntok = False, 0
        try:
            async with session.post(url, json=body) as r:
                if r.status == 200:
                    data = await r.json(content_type=None)
                    ntok = int(data.get("usage", {}).get("completion_tokens", 0))
                    ok = True
                else:
                    await r.read()
        except Exception:
            ok = False
        results.append((t0, time.perf_counter(), ok, ntok))


async def run_level(session, base, model, pool, args, level, sampler, lo, hi):
    url = base + "/v1/completions"
    results = []
    rnd = random.Random(args.seed + level)
    t_start = time.perf_counter()
    t_meas = t_start + args.warmup
    t_end = t_meas + args.duration
    tasks = [asyncio.create_task(worker(session, url, model, pool, args, t_end, results, rnd, lo, hi))
             for _ in range(level)]
    await asyncio.sleep(max(0.0, t_meas - time.perf_counter()))
    m0 = await fetch_metrics(session, base)
    await asyncio.sleep(max(0.0, t_end - time.perf_counter()))
    m1 = await fetch_metrics(session, base)
    t_end_real = time.perf_counter()
    await asyncio.gather(*tasks)  # drain: requests started before t_end finish

    in_win = [r for r in results if t_meas <= r[1] <= t_end_real]
    ok = [r for r in in_win if r[2]]
    win = t_end_real - t_meas
    lat = sorted(r[1] - r[0] for r in ok)

    def pct(v, q):
        return v[min(len(v) - 1, int(q * len(v)))] if v else float("nan")

    h = {k: hist_delta(hist(m0, n), hist(m1, n)) for k, n in HIST.items()}
    gen0, gen1 = scalar(m0, COUNTER["gen_tokens"]), scalar(m1, COUNTER["gen_tokens"])
    pre0, pre1 = scalar(m0, COUNTER["preempt"]), scalar(m1, COUNTER["preempt"])
    res = sampler.window(t_meas, t_end_real)

    point = {
        "concurrency": level,
        "window_s": round(win, 2),
        "completed": len(ok),
        "errors": len([r for r in in_win if not r[2]]),
        "req_per_s": len(ok) / win if win > 0 else float("nan"),
        "out_tok_per_s_client": sum(r[3] for r in ok) / win if win > 0 else float("nan"),
        "out_tok_per_s_server": (gen1 - gen0) / win if win > 0 and not math.isnan(gen0) else float("nan"),
        "ttft_mean_s": hist_mean(h["ttft"]), "ttft_p50_s": hist_quantile(h["ttft"], 0.5),
        "ttft_p95_s": hist_quantile(h["ttft"], 0.95),
        "itl_mean_s": hist_mean(h["itl"]), "itl_p95_s": hist_quantile(h["itl"], 0.95),
        "e2e_p50_s_server": hist_quantile(h["e2e"], 0.5), "e2e_p95_s_server": hist_quantile(h["e2e"], 0.95),
        "e2e_p50_s_client": pct(lat, 0.5), "e2e_p95_s_client": pct(lat, 0.95),
        "preemptions": (pre1 - pre0) if not math.isnan(pre0) else float("nan"),
        **res,
    }
    gpu = point["gpu_util_avg"]
    cpu_bound = point["client_cpu_avg"] >= args.cpu_limit and (math.isnan(gpu) or gpu < args.gpu_busy)
    point["valid"] = not cpu_bound and point["completed"] > 0
    point["note"] = "CPU-limited client" if cpu_bound else ("no completions" if point["completed"] == 0 else "")
    return point


def knee_hint(points):
    """First level where doubling load adds <10% throughput or p95 TTFT is 3x the lowest level's."""
    pts = [p for p in points if p["valid"]]
    if len(pts) < 2:
        return None
    base_ttft = pts[0]["ttft_p95_s"]
    for prev, cur in zip(pts, pts[1:]):
        gain = (cur["out_tok_per_s_server"] or cur["out_tok_per_s_client"]) / max(
            1e-9, prev["out_tok_per_s_server"] or prev["out_tok_per_s_client"]) - 1
        load_ratio = cur["concurrency"] / prev["concurrency"]
        if (gain < 0.10 * math.log2(load_ratio)) or (
                not math.isnan(base_ttft) and cur["ttft_p95_s"] > 3 * base_ttft):
            return prev["concurrency"], cur["concurrency"]
    return None


def fmt(v, d=2):
    return "—" if isinstance(v, float) and math.isnan(v) else (f"{v:.{d}f}" if isinstance(v, float) else str(v))


def print_table(points, model):
    cols = [("concurrency", 0), ("out_tok_per_s_server", 0), ("req_per_s", 2), ("ttft_p95_s", 3),
            ("itl_mean_s", 4), ("e2e_p95_s_client", 2), ("kv_max", 2), ("waiting_avg", 1),
            ("preemptions", 0), ("gpu_util_avg", 0), ("client_cpu_avg", 0), ("note", 0)]
    print(f"\n### {model}\n")
    print("| " + " | ".join(c for c, _ in cols) + " |")
    print("|" + "---|" * len(cols))
    for p in points:
        print("| " + " | ".join(fmt(p[c], d) if c != "note" else (p[c] or "ok") for c, d in cols) + " |")
    k = knee_hint(points)
    print("\nKnee hint: " + (f"between {k[0]} and {k[1]} concurrent requests" if k
                             else "not reached in this range (try higher levels or a bigger model)"))
    return k


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--model", required=True)
    ap.add_argument("--levels", default="16,64,128,256")
    ap.add_argument("--prompt-len", type=int, default=512)
    ap.add_argument("--max-tokens", type=int, default=128)
    ap.add_argument("--warmup", type=float, default=15)
    ap.add_argument("--duration", type=float, default=60)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--token-lo", type=int, default=1000, help="lowest token id used in prompts")
    ap.add_argument("--token-hi", type=int, default=30000, help="highest token id used in prompts")
    ap.add_argument("--cpu-limit", type=float, default=85, help="client CPU %% that counts as saturated")
    ap.add_argument("--gpu-busy", type=float, default=80, help="GPU util %% that counts as busy")
    ap.add_argument("--vllm-pid", type=int, default=0)
    ap.add_argument("--out", default="points.csv")
    args = ap.parse_args()

    levels = [int(x) for x in args.levels.split(",") if x.strip()]
    pool = make_prompt_pool(64, args.prompt_len, args.seed, args.token_lo, args.token_hi)
    conn = aiohttp.TCPConnector(limit=max(levels) + 8, ttl_dns_cache=300)
    timeout = aiohttp.ClientTimeout(total=600)
    async with aiohttp.ClientSession(connector=conn, timeout=timeout) as session:
        sampler = Sampler(session, args.base, args.vllm_pid)
        stop = asyncio.Event()
        stask = asyncio.create_task(sampler.run(stop))
        points = []
        for lv in levels:
            print(f"level {lv}: warmup {args.warmup:.0f}s + measure {args.duration:.0f}s ...", flush=True)
            p = await run_level(session, args.base, args.model, pool, args, lv, sampler,
                                args.token_lo, args.token_hi)
            p.update({"model": args.model, "prompt_len": args.prompt_len, "max_tokens": args.max_tokens})
            points.append(p)
            print(f"  done: {p['completed']} ok, {p['errors']} errors, "
                  f"{fmt(p['out_tok_per_s_server'], 0)} tok/s, TTFT p95 {fmt(p['ttft_p95_s'], 3)} s, "
                  f"client CPU {fmt(p['client_cpu_avg'], 0)}%, GPU {fmt(p['gpu_util_avg'], 0)}% "
                  f"{p['note']}", flush=True)
            if p["errors"] > 0 and p["completed"] == 0:
                print("  stopping: every request failed at this level", flush=True)
                break
        stop.set()
        await stask

    with open(args.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(points[0].keys()))
        w.writeheader()
        w.writerows(points)
    k = print_table(points, args.model)
    with open(os.path.splitext(args.out)[0] + "_summary.json", "w") as f:
        json.dump({"model": args.model, "knee_between": k, "points": points}, f, indent=2, default=str)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
