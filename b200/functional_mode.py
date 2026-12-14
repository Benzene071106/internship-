"""Configuration and evidence for the shared-GPU correctness queue."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re

IST = timezone(timedelta(hours=5, minutes=30))
MARKERS = {"mode": "functional", "measurements_valid": False}
HEADER = "Functional run \u2014 measurements NOT valid (shared GPU)"
JOBS = ("server-smoke", "gateway-smoke", "burstgpt-replay", "telemetry", "monitoring")


def settings(env):
    if env.get("FORCE") == "1":
        raise ValueError("FORCE=1 is refused in functional mode")
    if env.get("DRY_RUN") == "1" or "DRY_GPU_MEMORY_LIMIT_MIB" in env:
        raise ValueError("FUNCTIONAL is incompatible with DRY_RUN=1 or DRY_GPU_MEMORY_LIMIT_MIB")
    minimum = env.get("FUNC_MIN_FREE_MIB", "90000")
    utilization = env.get("FUNC_GPU_UTIL", "0.45")
    minutes = env.get("FUNC_MAX_MINUTES", "90")
    if not re.fullmatch(r"[1-9][0-9]{4,5}", minimum) or not 60000 <= int(minimum) <= 140000:
        raise ValueError("FUNC_MIN_FREE_MIB must be a whole number from 60000 to 140000")
    if not re.fullmatch(r"0\.([34][0-9]*|5([0-4][0-9]*|50*)?)", utilization):
        raise ValueError("FUNC_GPU_UTIL must be a decimal from 0.30 to 0.55")
    if not re.fullmatch(r"[1-9][0-9]{0,2}", minutes) or not 1 <= int(minutes) <= 120:
        raise ValueError("FUNC_MAX_MINUTES must be a whole number from 1 to 120")
    return dict(MARKERS, func_min_free_mib=int(minimum), func_gpu_util=utilization,
                func_max_minutes=int(minutes))


def usable_seconds(minutes, now=None):
    now = (now or datetime.now(IST)).astimezone(IST)
    if now >= now.replace(hour=17, minute=0, second=0, microsecond=0):
        raise ValueError("Functional launches close at 17:00 Asia/Kolkata")
    cutoff = now.replace(hour=17, minute=30, second=0, microsecond=0)
    # Leave up to 15 s for the child and 25 s for the shared server to stop.
    return min(minutes * 60, (cutoff - now).total_seconds()) - 45


def queue(path):
    jobs = tuple(text for line in path.read_text(encoding="utf-8").splitlines()
                 if (text := line.partition("#")[0].strip()))
    if jobs != JOBS:
        raise ValueError("Functional queue must contain the five ordered correctness checks")
    return jobs


def trace_path(root):
    return Path(os.environ.get("FUNC_BURSTGPT_DATA", root / "data/BurstGPT_1.csv")).expanduser().resolve()


def report(out, checks):
    lines = [f"# {HEADER}", "", "mode: functional", "measurements_valid: false", ""]
    for name in JOBS:
        passed, evidence, detail = checks.get(name, (False, "queue.log", "check did not run"))
        lines.append(f"- {'PASS' if passed else 'FAIL'} {name} \u2014 {evidence}"
                     + (f" ({detail})" if detail else ""))
    (out / "FUNCTIONAL_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
