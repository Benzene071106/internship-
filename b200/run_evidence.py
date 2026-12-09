"""Collect optional run evidence without exposing serving credentials."""
from ast import literal_eval
import json
import math
from pathlib import Path
import os
import re
import subprocess
import sys
from time import perf_counter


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
            total = sum(diffs)
            if math.isfinite(total) and all(math.isfinite(n) and n >= 0 for n in diffs):
                return total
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
    except (OSError, ValueError, subprocess.SubprocessError):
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


def engine_cpu_time(server):
    """Return cumulative seconds keyed by stable EngineCore process identity."""
    return {f"{child.pid}:{child.create_time()}": sum(child.cpu_times()[:2])
            for child in server.children(recursive=True)
            if child.name().upper().startswith("VLLM::ENGINECOR")}


def capture_worker(log_path, pid, before):
    result = {"errors": {}}
    def optional(name, fn):
        try:
            result[name] = fn()
        except Exception as exc:
            result["errors"][name] = type(exc).__name__

    if before:
        optional("server_config", lambda: server_config(log_path))

    def process_snapshot():
        import psutil
        server = psutil.Process(pid)
        optional("engine", lambda: {"at": perf_counter(), "seconds": engine_cpu_time(server)})
        return server, psutil

    server = psutil = None
    if pid:
        try:
            server, psutil = process_snapshot()
        except Exception as exc:
            result["errors"]["vllm_process"] = type(exc).__name__

    def gpu_snapshot():
        import pynvml
        pynvml.nvmlInit()
        try:
            device = pynvml.nvmlDeviceGetHandleByIndex(int(os.environ.get("GPU_INDEX", "0")))
            if before:
                optional("gpu", lambda: gpu_details(pynvml, device))
            optional("other_gpu_memory_mib", lambda: other_compute_memory_mib(pynvml, device, server, psutil))
        finally:
            pynvml.nvmlShutdown()

    optional("nvml", gpu_snapshot)
    return result


def capture(root, log_path, pid, *, before):
    command = [sys.executable, "-m", "b200.run_evidence", str(log_path or ""), str(pid or 0),
               "before" if before else "after"]
    try:
        result = subprocess.run(command, cwd=root, check=True, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, encoding="utf-8", timeout=5)
        payload = json.loads(result.stdout)
        if not isinstance(payload, dict):
            raise ValueError("invalid evidence response")
        return payload
    except Exception as exc:
        return {"errors": {"worker": type(exc).__name__}}


def engine_cpu_pct(before, after):
    if not before or not after or not before["seconds"] or before["seconds"].keys() != after["seconds"].keys():
        return None
    elapsed = after["at"] - before["at"]
    diffs = [after["seconds"][key] - previous for key, previous in before["seconds"].items()]
    if math.isfinite(elapsed) and elapsed > 0 and all(math.isfinite(n) and n >= 0 for n in diffs):
        return 100 * sum(diffs) / elapsed
    return None


def evidence_fields(summary, metric_windows, commit, before, after):
    """Add evidence without replacing or reordering existing summary and point fields."""
    errors = {"before": before.get("errors", {}), "after": after.get("errors", {})}
    if commit is None:
        errors["git_commit"] = "unavailable"
    version, flags = before.get("server_config", (None, {}))
    gpu = dict.fromkeys(("gpu_name", "gpu_driver", "gpu_power_limit_w"))
    gpu.update(before.get("gpu") or {})
    environment = {"git_commit": commit, "vllm_version": version, "vllm_flags": flags, **gpu,
                   "engine_cpu_pct_run": engine_cpu_pct(before.get("engine"), after.get("engine")),
                   "other_gpu_memory_before_mib": before.get("other_gpu_memory_mib"),
                   "other_gpu_memory_after_mib": after.get("other_gpu_memory_mib")}
    required = ("git_commit", "vllm_version", "gpu_name", "gpu_driver", "gpu_power_limit_w",
                "engine_cpu_pct_run", "other_gpu_memory_before_mib", "other_gpu_memory_after_mib")
    missing = [key for key in required if environment[key] is None]
    missing.extend(f"vllm_flags.{key}" for key in ("max_model_len", "max_num_seqs", "max_num_batched_tokens",
                                                  "gpu_memory_utilization") if flags.get(key) is None)
    windows, additions = [], []
    for index, point in enumerate(summary["points"]):
        m0, m1 = metric_windows[index] if index < len(metric_windows) else ({}, {})
        prefix = prefix_cache(m0, m1, flags.get("enable_prefix_caching"))
        additions.append(prefix)
        clocks = {key: finite_metric(point.get(key)) for key in (
            "gpu_clock_avg", "gpu_clock_min", "gpu_mem_clock_avg")}
        level = point["concurrency"]
        missing.extend(f"level.{level}.{key}" for key, value in clocks.items() if value is None)
        if prefix["prefix_cache_hit_rate"] is None and prefix["prefix_cache_status"] != "caching disabled":
            missing.append(f"level.{level}.prefix_cache_hit_rate")
        windows.append({"concurrency": level, **clocks})
    environment.update(windows=windows, missing_evidence=missing, capture_errors=errors,
                       evidence_complete=not missing and not any(errors.values()))
    return additions, environment


def enrich(summary, metric_windows, commit, before, after):
    try:
        additions, environment = evidence_fields(summary, metric_windows, commit, before, after)
    except Exception as exc:
        additions = [prefix_cache({}, {}, None) for _ in summary["points"]]
        environment = {"evidence_complete": False, "capture_errors": {"enrich": type(exc).__name__}}
    for point, fields in zip(summary["points"], additions):
        for key, value in fields.items():
            point.setdefault(key, value)
    summary.setdefault("git_commit", commit)
    summary.setdefault("environment", environment)


if __name__ == "__main__":
    log, pid, phase = sys.argv[1:]
    print(json.dumps(capture_worker(Path(log) if log else None, int(pid), phase == "before"), allow_nan=False))
