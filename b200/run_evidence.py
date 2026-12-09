"""Collect optional run evidence without exposing serving credentials."""
from ast import literal_eval
import math
from pathlib import Path
import re
import subprocess


PREFIX_NAMES = ("vllm:prefix_cache", "vllm:gpu_prefix_cache")
SERVE_FLAGS = ("max_model_len", "max_num_seqs", "max_num_batched_tokens", "gpu_memory_utilization",
               "enable_prefix_caching", "tensor_parallel_size", "dtype", "quantization", "attention_backend")
VERSION = re.compile(r"(?:API server version\s+|LLM engine \(v)([0-9][a-zA-Z0-9.+-]*)")
ENGINE_FLAG = re.compile(
    r"\b(" + "|".join(SERVE_FLAGS) + r")=(None|True|False|-?[0-9]+(?:\.[0-9]+)?|'[^'\r\n]*'|\"[^\"\r\n]*\")")


def finite_metric(value):
    return value if isinstance(value, (float, int)) and math.isfinite(value) else None


def prefix_cache(before, after, enabled):
    if enabled is False:
        return {"prefix_cache_status": "caching disabled", "prefix_cache_hit_rate": None,
                "prefix_cache_hits": None, "prefix_cache_queries": None}

    def delta(prefix, key):
        aliases = (f"{prefix}_{key}_total", f"{prefix}_{key}")
        for name in aliases:
            if name not in before or name not in after:
                continue
            left, right = dict(before[name]), dict(after[name])
            if left.keys() != right.keys() or not left:
                return None
            diffs = [right[labels] - value for labels, value in left.items()]
            if all(math.isfinite(n) and n >= 0 for n in diffs):
                return sum(diffs)
        return None

    for prefix in PREFIX_NAMES:
        hits, queries = delta(prefix, "hits"), delta(prefix, "queries")
        if hits is not None and queries is not None and 0 <= hits <= queries:
            return {"prefix_cache_status": "measured" if queries else "no queries",
                    "prefix_cache_hit_rate": hits / queries if queries else None,
                    "prefix_cache_hits": hits, "prefix_cache_queries": queries}
    return {"prefix_cache_status": "unavailable", "prefix_cache_hit_rate": None,
            "prefix_cache_hits": None, "prefix_cache_queries": None}


def server_config(path: Path | None):
    version = None
    flags = {}
    if path is not None:
        try:
            with path.open(encoding="utf-8", errors="replace") as file:
                for line in file:
                    if match := VERSION.search(line):
                        version = match[1]
                    if "non-default args:" in line:
                        try:
                            values = literal_eval(line.split("non-default args:", 1)[1].strip())
                        except (SyntaxError, ValueError):
                            continue
                        if isinstance(values, dict):
                            flags.update({key: values[key] for key in SERVE_FLAGS
                                          if key in values and type(values[key]) in (str, int, float, bool, type(None))})
                    if "LLM engine (v" in line:
                        for key, value in ENGINE_FLAG.findall(line):
                            flags[key] = literal_eval(value)
        except OSError:
            pass
    return version, flags


def git_commit(root: Path):
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root,
                                       encoding="utf-8", stderr=subprocess.DEVNULL, timeout=5).strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def nvml_read(nvml, method, *args):
    if nvml is None:
        return None
    try:
        value = getattr(nvml, method)(*args)
        return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
    except (AttributeError, nvml.NVMLError):
        return None


def gpu_details(nvml, device):
    if device is None:
        return {"gpu_name": None, "gpu_driver": None, "gpu_power_limit_w": None}
    power_mw = nvml_read(nvml, "nvmlDeviceGetPowerManagementLimit", device)
    return {"gpu_name": nvml_read(nvml, "nvmlDeviceGetName", device),
            "gpu_driver": nvml_read(nvml, "nvmlSystemGetDriverVersion"),
            "gpu_power_limit_w": power_mw / 1000 if power_mw is not None else None}


def other_compute_memory_mib(nvml, device, server, psutil):
    if device is None or server is None or psutil is None:
        return None
    try:
        ours = {proc.pid for proc in server.children(recursive=True)} | {server.pid}
    except psutil.Error:
        return None
    processes = nvml_read(nvml, "nvmlDeviceGetComputeRunningProcesses", device)
    if not processes or not any(proc.pid in ours for proc in processes):
        return None  # NVML and psutil can see different PID namespaces.
    memory = [proc.usedGpuMemory for proc in processes if proc.pid not in ours]
    if any(not isinstance(value, int) or value < 0 or value >= 2**63 for value in memory):
        return None
    return sum(memory) / (1024**2)


def summarize_environment(base, points):
    required = ("git_commit", "gpu_name", "gpu_driver", "vllm_version", "gpu_power_limit_w")
    missing = [key for key in required if base.get(key) is None]
    missing.extend(f"vllm_flags.{name}" for name in ("max_model_len", "max_num_seqs", "max_num_batched_tokens", "gpu_memory_utilization")
                   if base["vllm_flags"].get(name) is None)
    windows = []
    for point in points:
        fields = ("gpu_clock_avg", "gpu_clock_min", "gpu_mem_clock_avg", "vllm_engine_cpu_avg",
                  "other_gpu_memory_before_mib", "other_gpu_memory_after_mib")
        window = {key: finite_metric(point.get(key)) for key in fields}
        missing.extend(f"level.{point['concurrency']}.{key}" for key, value in window.items() if value is None)
        if point.get("prefix_cache_hit_rate") is None and point.get("prefix_cache_status") != "caching disabled":
            missing.append(f"level.{point['concurrency']}.prefix_cache_hit_rate")
        windows.append({"concurrency": point["concurrency"], **window})
    return dict(base, windows=windows, evidence_complete=not missing, missing_evidence=missing)
