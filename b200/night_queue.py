"""Run an ordered, resumable queue on the dedicated B200 after Stage 0."""
import argparse
from collections import deque
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import csv
import errno
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
from tempfile import NamedTemporaryFile, mkdtemp
from time import monotonic, sleep
from urllib.request import Request, urlopen

from b200 import functional_mode
from b200.make_rate_baseline import BASELINE
from b200.loadtest import GAUGE, parse_metrics, scalar
from b200.prefix_cache import PREFIX_CACHE_REASON, has_prefix_reuse, log_offset, window_peak_pct
from b200.queue_dependencies import offline_model_env, preflight as dependency_preflight
from b200.queue_notifications import Notifications
from b200.sweep_manifest import verify_server
from bench.b200_gateway_results import ARMS, RATES, WARMUP_SECONDS, report as gateway_report
from bench.crosscheck import make_corpus, native_command as matched_native_command, prompt_count, read_corpus
from bench.gateway_results import MIN_P95_REQUESTS, summarize
from bench.guidellm_crosscheck import (VERSION as GUIDELLM_VERSION, THROUGHPUT_LIMIT, TTFT_LIMIT,
                                       build_corpus as guide_corpus, command as guide_command,
                                       comparison as guide_comparison, compare_metric, parse_report as parse_guide)


ROOT = Path(__file__).resolve().parents[1]
MODEL = "Qwen/Qwen3-32B-FP8"
SHAPES = ((256, 64), (256, 512), (2048, 64), (2048, 512))
SWEEP_LEVELS = (16, 32, 64, 128, 192, 256, 384, 512)
CONTROL_BRACKETS = {"pre": "gateway-controls", "post": "controls-post"}
CONTROL_JOBS = tuple(CONTROL_BRACKETS.values())
JOBS = ("sweep", "gateway", "crosscheck", "repeats", "openloop", *CONTROL_JOBS, "guidellm-check")
CONTROL_DURATION = 120
CONTROL_WARMUP = 30
CONTROL_MODES = 3  # A/A, delay10, normal
CONTROL_ARMS = CONTROL_MODES * (len(ARMS) + 1)
START_LIMIT = 3  # one initial start and at most two restarts
NEIGHBOUR_MEMORY = "NEIGHBOUR_MEMORY"
NEIGHBOUR_LIMIT_MIB = 2048
GPU_EVIDENCE_TIMEOUT = 5
MEMORY_FAILURE = re.compile(r"out of memory|OutOfMemory|Free memory on device|GPU still has \d+ MiB in use", re.I)


@dataclass(frozen=True)
class Step:
    shape: tuple[int, int]
    level: int = 0
    arm: str = ""
    repeat: int = 0
    percent: int = 0
    seconds: int = 240

    @property
    def tag(self):
        return f"p{self.shape[0]}_o{self.shape[1]}"

    @property
    def key(self):
        return "-".join(filter(None, (self.tag, f"c{self.level}" if self.level else "",
                                     self.arm, f"r{self.repeat}" if self.repeat else "",
                                     f"q{self.percent}" if self.percent else "")))


def steps_for(job, dry=False):
    shapes = SHAPES[:1] if dry else SHAPES
    if job == "sweep":
        return [Step(shape, level) for shape in shapes for level in ((64,) if dry else SWEEP_LEVELS)]
    if job in CONTROL_JOBS:
        return [Step(SHAPES[0], arm="controls", seconds=CONTROL_MODES * (
            len(ARMS) * (CONTROL_DURATION + CONTROL_WARMUP) + WARMUP_SECONDS + 1))]
    if job == "gateway":
        return [Step(SHAPES[0], RATES[0], "warmup", seconds=WARMUP_SECONDS)] + [
            Step(SHAPES[0], rate, arm, seconds=120)
            for rate in (RATES[:1] if dry else RATES) for arm in ARMS]
    if job == "guidellm-check":
        return [Step(SHAPES[0], 64, "guidellm")]
    if job == "crosscheck":
        return [Step(SHAPES[0], level, "vllm") for level in ((64,) if dry else (64, 384))]
    if job == "repeats":
        return [Step(shape, level, repeat=repeat, seconds=180) for shape in shapes
                for level in ((64,) if dry else (64, 256, 512))
                for repeat in ((1,) if dry else (1, 2, 3))]
    if job == "openloop":
        return [Step(shape, percent=percent) for shape in shapes for percent in ((50,) if dry else (50, 80, 100))]
    raise ValueError(f"Unknown job: {job}")


def read_jobs(path):
    entries = (line.partition("#")[0].strip() for line in path.read_text(encoding="utf-8").splitlines())
    jobs = tuple(filter(None, entries))
    return validate_jobs(jobs, path)


def validate_jobs(jobs, source):
    if not jobs or len(set(jobs)) != len(jobs) or any(job not in JOBS for job in jobs):
        raise ValueError(f"Expected distinct job names from {', '.join(JOBS)} in {source}")
    if "guidellm-check" in jobs and ("crosscheck" not in jobs or
                                    jobs.index("crosscheck") > jobs.index("guidellm-check")):
        raise ValueError("guidellm-check requires crosscheck earlier in the same queue")
    if "gateway" in jobs:
        position = jobs.index("gateway")
        if (("gateway-controls" in jobs and jobs.index("gateway-controls") > position)
                or ("controls-post" in jobs and jobs.index("controls-post") < position)):
            raise ValueError("gateway controls must bracket the gateway job in pre, gateway, post order")
    return tuple(jobs)


def seconds_for(step, dry):
    if step.arm == "controls":
        return CONTROL_MODES * (len(ARMS) * 31 + WARMUP_SECONDS + 1) if dry else step.seconds
    return 30 if dry else step.seconds


def warmup_for(dry, step=None):
    return 1 if dry or (step and step.arm == "warmup") else 30


def duration_text(seconds):
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours}h {minutes:02}m {seconds % 60:02}s"


def print_plan(jobs, dry, batch_tokens):
    descriptions = {
        "sweep": "streaming; KV flag and preemptions",
        "gateway": "30 s discarded warmup, then Poisson ABAB at 10/20 req/s",
        "gateway-controls": "A/A, delay10, and normal ABAB controls with 30 s discarded warmup each",
        "controls-post": "post bracket: A/A, delay10, and normal ABAB controls with 30 s discarded warmup each",
        "crosscheck": "ours vs vLLM bench serve; matched fixed batches and warmup",
        "guidellm-check": "GuideLLM 0.9.0; matched corpus, 256:64, c=64",
        "repeats": "median and min-max across repeats",
        "openloop": "Poisson arrivals from the published sweep baseline",
    }
    print(f"DRY_RUN={int(dry)} plan | MAX_BATCHED_TOKENS={batch_tokens or 'vLLM default'}")
    print("| Order | Job | Work | Planned time |")
    print("|---:|---|---|---:|")
    total = 0
    for index, job in enumerate(jobs, 1):
        steps = steps_for(job, dry)
        seconds = sum(seconds_for(step, dry) for step in steps)
        if job in ("sweep", "gateway", "repeats"):
            seconds += sum(warmup_for(dry, step) for step in steps)
        total += seconds
        first = steps[0]
        arms = CONTROL_ARMS if job in CONTROL_JOBS else len(steps)
        count = f"{arms} arm(s)"
        if dry and job not in CONTROL_JOBS:
            where = f"{first.shape[0]}:{first.shape[1]}"
            where += (f", {first.level} req/s" if job == "gateway" else
                      f", c={first.level}" if first.level else f", {first.percent}% rate")
            count += f", {where}, 30 s measurement"
        print(f"| {index} | {job} | {count}; {descriptions[job]} | {duration_text(seconds)} |")
    print(f"Planned total: {duration_text(total)} plus server startup and drains.")
    print("Native vLLM timings use request counts sized to the target duration.")
    print("Failure: record and continue. One shared server; two restarts maximum.")


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_state_file(path, contents):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        temp.write(contents)
        temporary = Path(temp.name)
    temporary.replace(path)


STATUS_REFRESH_INTERVAL = 15


class Manifest:
    def __init__(self, out, jobs, settings, notifications=None):
        self.out = out
        self.notifications = notifications
        self.current = {}
        self.stop_at = None
        self.next_status_refresh = monotonic() + STATUS_REFRESH_INTERVAL
        self.path = out / "queue_manifest.json"
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            if self.data["settings"] != settings or tuple(self.data["job_order"]) != jobs:
                raise ValueError("Existing queue uses different jobs or settings; choose a new OUT")
        else:
            self.data = {
                "schema_version": "1", "started_at": stamp(), "settings": settings, "job_order": jobs,
                "server_attempts": [],
                "jobs": {job: {"status": "pending", "reason": "", "steps": {}} for job in jobs},
            }
            if settings.get("mode") == "functional":
                self.data.update(functional_mode.MARKERS)
            self.save()

    @property
    def functional(self):
        return self.data["settings"].get("mode") == "functional"

    def remaining_time(self, now):
        if self.functional:
            return "bounded"
        dry = self.data["settings"].get("dry_run", False)
        seconds = 0
        for name, entry in self.data["jobs"].items():
            if entry["status"] in ("completed", "failed", "skipped"):
                continue
            for step in steps_for(name, dry):
                progress = entry["steps"].get(step.key, {})
                if progress.get("status") == "completed":
                    continue
                duration = seconds_for(step, dry)
                if name in ("sweep", "gateway", "repeats"):
                    duration += warmup_for(dry, step)
                if self.current.get("job") == name and self.current.get("key") == step.key:
                    if started := self.current.get("started_at"):
                        duration -= (now - datetime.fromisoformat(started)).total_seconds()
                seconds += max(0, duration)
        return duration_text(int(seconds))

    def save(self):
        self.data["updated_at"] = stamp()
        self.data["current"] = self.current.copy()
        write_state_file(self.path, json.dumps(self.data, indent=2, allow_nan=False) + "\n")
        updated = datetime.fromisoformat(self.data["updated_at"])
        ist = updated.astimezone(timezone(timedelta(hours=5, minutes=30)))
        jobs = self.data["jobs"].values()
        done = sum(entry["status"] == "completed" for entry in jobs)
        failed = sum(entry["status"] == "failed" for entry in jobs)
        lines = [
            "# B200 Night Queue", "",
            f"Last update: {updated:%Y-%m-%d %H:%M:%S} UTC | {ist:%Y-%m-%d %H:%M:%S} IST",
            f"Current job: {self.current.get('job', 'idle')}",
            f"Current shape/level: {self.current.get('shape', '-')} / {self.current.get('level', '-')}",
            f"Jobs done/failed: {done}/{failed}",
            f"ETA: {self.remaining_time(updated)} remaining (measurement and warmup, excluding drains)", "",
            "| Job | Status | Completed steps | Reason |", "|---|---|---:|---|",
        ]
        if self.functional:
            lines[0:2] = [f"# {functional_mode.HEADER}", "", "mode: functional", "measurements_valid: false", ""]
            lines = [line for line in lines if not line.startswith("ETA:")]
        for name in self.data["job_order"]:
            entry = self.data["jobs"][name]
            done = sum(item["status"] == "completed" for item in entry["steps"].values())
            reason = entry["reason"].replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {name} | {entry['status']} | {done} | {reason} |")
        lines.append("")
        lines.append(f"Server starts: {len(self.data['server_attempts'])}/{START_LIMIT}.")
        write_state_file(self.out / "STATUS.md", "\n".join(lines) + "\n")
        self.next_status_refresh = monotonic() + STATUS_REFRESH_INTERVAL

    def tick(self):
        now = monotonic()
        if self.stop_at is not None and now >= self.stop_at:
            raise KeyboardInterrupt("Functional time box reached")
        if self.current and now >= self.next_status_refresh:
            self.next_status_refresh = now + STATUS_REFRESH_INTERVAL
            try:
                self.save()
            except OSError:
                print("warning: cannot refresh queue status", file=sys.stderr)
        if self.notifications:
            self.notifications.tick(self.current)

    def job_finished(self, job, status):
        if self.notifications:
            self.notifications.job_finished(job, status)

    def result_dir(self, name, key):
        step = self.data["jobs"].get(name, {}).get("steps", {}).get(key)
        if step and step["status"] == "completed":
            return self.out / step["result"]


@contextmanager
def queue_lock(out):
    import fcntl

    out.mkdir(parents=True, exist_ok=True)
    with (out / ".night-queue.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def process_start(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
        return f"{boot}:{fields[19]}" if fields[0] != "Z" else None
    except (OSError, IndexError):
        return None


def stop_previous_gateways(out):
    owned = []
    for record in out.glob("gateway*/*/attempt-*/gateway-processes/[0-9]*"):
        if not record.name.isascii() or not record.name.isdecimal():
            continue
        pid = int(record.name)
        identity = record.read_text(encoding="utf-8").strip()
        if pid <= 1 or not identity or process_start(pid) != identity:
            continue
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGTERM)
                owned.append((pid, identity))
        except ProcessLookupError:
            continue
    return owned


def wait_gateway_port(manifest, port=8001):
    owned = stop_previous_gateways(manifest.out)
    deadline = monotonic() + 30
    while True:
        active = [pid for pid, identity in owned if process_start(pid) == identity]
        try:
            with socket.socket() as probe:
                if os.name != "nt":
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", port))
            if not active:
                return
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE and getattr(exc, "winerror", None) != 10048:
                raise
        remaining = deadline - monotonic()
        if remaining <= 0:
            owner = ", ".join(map(str, active)) or "unknown process"
            raise RuntimeError(f"port {port} still in use by {owner}")
        manifest.tick()
        sleep(min(1, remaining))


class ServerDown(RuntimeError):
    pass


class ServerUnstable(RuntimeError):
    pass


def evidence_query(selector, query):
    try:
        result = subprocess.run(["nvidia-smi", "-i", selector, query, "--format=csv,noheader,nounits"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=GPU_EVIDENCE_TIMEOUT, check=True)
        return result.stdout, None
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)


def compute_apps(selector):
    raw, error = evidence_query(selector, "--query-compute-apps=gpu_uuid,pid,process_name,used_gpu_memory")
    apps = []
    for fields in csv.reader((raw or "").splitlines(), skipinitialspace=True):
        try:
            uuid, pid, name, memory = fields
            apps.append({"gpu_uuid": uuid, "pid": int(pid), "name": name,
                         "memory_mib": int(memory) if memory.isdecimal() else None})
        except ValueError:
            error = "unrecognized compute-apps row"
    return {"raw": raw, "entries": apps, "error": error}


def log_tail(path):
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            return {"file": path.name, "last_40_lines": [line.rstrip("\r\n") for line in deque(stream, 40)]}
    except OSError as exc:
        return {"file": path.name, "last_40_lines": [], "error": str(exc)}


class SharedServer:
    def __init__(self, manifest, port, batch_tokens):
        self.manifest = manifest
        self.port = port
        self.batch_tokens = batch_tokens
        self.process = None

    @property
    def attempts(self):
        return self.manifest.data["server_attempts"]

    def owned(self, attempt):
        pid = attempt.get("wrapper_pid")
        if self.process is not None and self.process.pid == pid and self.process.poll() is not None:
            return False
        return bool(pid and attempt.get("proc_start") and process_start(pid) == attempt["proc_start"])

    def exit_code(self, attempt):
        if self.process is not None and self.process.pid == attempt.get("wrapper_pid"):
            return self.process.poll()
        return None

    def record_server_evidence(self, attempt, phase, detail):
        selector = attempt.get("gpu_selector")
        evidence_key, reason_key = f"{phase}_evidence", f"{phase}_reason"
        if selector is None or evidence_key in attempt:
            return attempt.get(reason_key, detail)
        directory = self.manifest.out / attempt["directory"]
        exit_code = self.exit_code(attempt)
        logs = sorted(directory.glob("vllm_*.log"))
        before = attempt["prelaunch_compute_apps"]
        raw, gpu_error = evidence_query(selector, "--query-gpu=uuid,memory.used,utilization.gpu")
        try:
            (uuid, memory, util), = csv.reader((raw or "").splitlines(), skipinitialspace=True)
            gpu = {"uuid": uuid, "memory_used_mib": int(memory) if memory.isdecimal() else None,
                   "utilization_pct": int(util) if util.isdecimal() else None}
        except ValueError:
            gpu = None
            gpu_error = gpu_error or "unrecognized GPU sample"
        current = compute_apps(selector)
        # nvidia-smi may report host PIDs inside a container. A numeric match
        # against a container PID cannot prove who owns a GPU allocation.
        # Apps already present before launch are external to this attempt.
        # After a normal launcher exit, a removed lock means cleanup finished.
        no_server = exit_code is not None and exit_code >= 0 and not (directory / ".sweep.lock").exists()
        external = {(a["gpu_uuid"], a["pid"], a["name"]) for a in before["entries"]}
        # A previous wrapper may have died without reaping vLLM. A surviving
        # allocation first seen during that attempt is still ambiguous.
        older_unknown = {tuple(key) for prior in self.attempts if prior is not attempt
                         for key in prior.get("unattributed_gpu_apps", [])}
        own_unknown = {tuple(key) for key in attempt.get("unattributed_gpu_apps", [])}
        neighbour = unattributed = 0
        counted = set()
        for app in current["entries"]:
            key = (app["gpu_uuid"], app["pid"], app["name"])
            if (gpu is None or key[0] != gpu["uuid"] or key in counted
                    or app["memory_mib"] is None):
                continue
            counted.add(key)
            if key not in older_unknown and (key in external or (no_server and key not in own_unknown)):
                neighbour += app["memory_mib"]
            else:
                unattributed += app["memory_mib"]
                own_unknown.add(key)
        attempt["unattributed_gpu_apps"] = sorted(own_unknown)
        vllm_tail = log_tail(logs[-1]) if logs else None
        launcher_tail = log_tail(directory / "launcher.log")
        lines = [*(vllm_tail["last_40_lines"] if vllm_tail else []), *launcher_tail["last_40_lines"]]
        # Another process holding memory is only the cause when a log shows a memory failure.
        memory_failure = any(MEMORY_FAILURE.search(line) for line in lines)
        crowded = neighbour > NEIGHBOUR_LIMIT_MIB
        if detail == "READY":
            reason = detail
        elif self.manifest.functional:
            reason = f"{detail}; memory error in logs" if memory_failure else detail
        elif crowded and memory_failure:
            reason = NEIGHBOUR_MEMORY
        elif crowded:
            reason = f"{detail}; neighbour holds {neighbour} MiB"
        else:
            reason = detail
        filename = f"server_{phase}_summary.json"
        attempt.update({evidence_key: filename, reason_key: reason})
        known = gpu is not None and current["raw"] is not None
        payload = {"captured_at": stamp(), "phase": phase, "reason": reason, "detail": detail,
                   "wrapper_exit_code": exit_code, "gpu_selector": selector, "gpu": gpu, "gpu_raw": raw,
                   "gpu_error": gpu_error, "compute_apps": current, "prelaunch_compute_apps": before,
                   "neighbour_memory_mib": neighbour if known else None,
                   "unattributed_memory_mib": unattributed if known else None,
                   "memory_failure_in_log": memory_failure,
                   "vllm_log": vllm_tail, "launcher_log": launcher_tail}
        if self.manifest.functional:
            payload.update(functional_mode.MARKERS)
        try:
            output_json(directory / filename, payload)
        except OSError as exc:
            attempt.pop(evidence_key, None)
            attempt[f"{evidence_key}_error"] = str(exc)
            print(f"warning: could not save {filename}: {exc}", file=sys.stderr, flush=True)
        return reason

    def stop_functional_worker(self, attempt):
        record = self.manifest.out / attempt["directory"] / "queue-server.worker"
        try:
            raw_pid, started = record.read_text(encoding="utf-8").splitlines()
            pid = int(raw_pid)
            if pid > 1 and process_start(pid) == started and os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
                deadline = monotonic() + 3
                while process_start(pid) == started and monotonic() < deadline:
                    sleep(0.1)
                if process_start(pid) == started:
                    raise ServerUnstable("Functional vLLM worker did not stop after SIGKILL")
        except (FileNotFoundError, ProcessLookupError):
            pass

    def stop(self, attempt):
        if self.owned(attempt):
            os.kill(attempt["wrapper_pid"], signal.SIGTERM)
            deadline = monotonic() + 25
            while self.owned(attempt) and monotonic() < deadline:
                sleep(0.25)
            if self.owned(attempt):
                if not self.manifest.functional:
                    reason = self.record_server_evidence(attempt, "exit", "vLLM launcher did not stop after SIGTERM")
                    raise ServerUnstable(reason)
                self.stop_functional_worker(attempt)
                if self.owned(attempt):
                    os.kill(attempt["wrapper_pid"], signal.SIGKILL)
                    if self.process is not None and self.process.pid == attempt["wrapper_pid"]:
                        self.process.wait(timeout=3)
        if self.manifest.functional:
            self.stop_functional_worker(attempt)
        if self.process is not None:
            self.process.poll()

    def ready(self, attempt):
        path = self.manifest.out / attempt["directory"] / "queue-server.ready"
        try:
            base, alias, pid, index, uuid, log, model, wrapper = path.read_text(encoding="utf-8").splitlines()
            if int(wrapper) != attempt["wrapper_pid"] or not verify_server(base, alias):
                return None
            device = subprocess.run(["nvidia-smi", "-i", index, "--query-gpu=uuid", "--format=csv,noheader"],
                                    capture_output=True, text=True, timeout=8, check=True)
            if device.stdout.strip() != uuid or model != MODEL:
                return None
            return {"base": base, "pid": int(pid), "log": log, "ready_file": str(path),
                    "gpu_index": index, "attempt": attempt}
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    def acquire(self):
        while True:
            if self.manifest.functional:
                self.manifest.tick()
            if self.attempts:
                last = self.attempts[-1]
                if self.owned(last):
                    ready = self.ready(last)
                    if ready:
                        return ready
                    if last["status"] == "starting":
                        ready = self.wait_ready(last)
                        if ready:
                            return ready
                    if last["status"] == "ready" and self.worker_alive(last):
                        # A transient identity probe does not justify restarting a live server.
                        sleep(2)
                        ready = self.ready(last)
                        if ready:
                            return ready
                        if self.worker_alive(last):
                            raise RuntimeError("shared vLLM identity check failed")
                    self.stop(last)
                if last["status"] == "ready":
                    reason = last.get("exit_reason") or self.record_server_evidence(
                        last, "exit", "vLLM exited after becoming ready")
                    last.update(status="failed", reason=reason)
                elif last["status"] == "starting":
                    reason = self.record_server_evidence(last, "start", "vLLM launcher vanished before readiness")
                    last.update(status="failed", reason=reason)
                self.manifest.save()
            if len(self.attempts) >= START_LIMIT:
                detail = self.attempts[-1].get("reason")
                if detail == NEIGHBOUR_MEMORY:
                    raise ServerUnstable(detail)
                raise ServerUnstable(f"server unstable: {detail}" if detail else "server unstable")
            parent = self.manifest.out / "server"
            parent.mkdir(exist_ok=True)
            directory = Path(mkdtemp(prefix=f"start-{len(self.attempts) + 1:02}-", dir=parent))
            env = dict(os.environ, OUT=str(directory), MODEL=MODEL, PORT=str(self.port),
                       MAX_BATCHED_TOKENS=self.batch_tokens, FORCE=force_value(self.manifest), QUEUE_SERVER_ONLY="1",
                       GATEWAY_ACCEPTANCE="0", MAX_SEQS="512", MAX_LEN="4096", GPU_UTIL="0.85",
                       PIP_USER="0", SHAPES="256:64", LEVELS="64",
                       VLLM_ATTENTION_BACKEND="FLASH_ATTN", VLLM_USE_FLASHINFER_SAMPLER="0")
            if self.manifest.functional:
                settings = self.manifest.data["settings"]
                env.update(FUNCTIONAL="1", FUNC_MIN_FREE_MIB=str(settings["func_min_free_mib"]),
                           FUNC_GPU_UTIL=settings["func_gpu_util"], GPU_UTIL=settings["func_gpu_util"],
                           OPS_PUBLISH="0", DRY_RUN="0")
                env.pop("DRY_GPU_MEMORY_LIMIT_MIB", None)
            else:
                env.pop("FUNCTIONAL", None)
            selector = env.get("CUDA_VISIBLE_DEVICES") or "0"
            attempt = {"directory": str(directory.relative_to(self.manifest.out)), "started_at": stamp(),
                       "status": "starting", "pending_drain": False, "gpu_selector": selector,
                       "prelaunch_compute_apps": compute_apps(selector)}
            self.attempts.append(attempt)
            self.manifest.save()
            try:
                with (directory / "launcher.log").open("xb") as log:
                    self.process = subprocess.Popen(["bash", "b200/full_sweep.sh"], cwd=ROOT, env=env,
                                                    start_new_session=True, stdout=log, stderr=subprocess.STDOUT)
            except OSError as exc:
                reason = self.record_server_evidence(attempt, "start", f"vLLM launcher could not start: {exc}")
                attempt.update(status="failed", reason=reason)
                self.manifest.save()
                continue
            attempt.update(wrapper_pid=self.process.pid, proc_start=process_start(self.process.pid))
            self.manifest.save()
            ready = self.wait_ready(attempt)
            if ready:
                return ready
            if self.manifest.functional and "memory error in logs" in attempt["reason"]:
                raise ServerUnstable(attempt["reason"])

    def wait_ready(self, attempt):
        deadline = monotonic() + 120 + 1220
        while self.owned(attempt) and monotonic() < deadline:
            self.manifest.tick()
            ready = self.ready(attempt)
            if ready:
                attempt.update(status="ready", worker_pid=ready["pid"], worker_start=process_start(ready["pid"]))
                self.record_server_evidence(attempt, "start", "READY")
                self.manifest.save()
                return ready
            sleep(2)
        attempt["status"] = "failed"
        code = self.exit_code(attempt)
        if code is not None:
            detail = f"vLLM launcher exited before readiness (code {code})"
        elif self.owned(attempt):
            detail = "vLLM readiness timed out"
        else:
            detail = "vLLM launcher disappeared before readiness"
        attempt["reason"] = self.record_server_evidence(attempt, "start", detail)
        self.manifest.save()
        return None

    def worker_alive(self, attempt):
        return bool(attempt.get("worker_start")) and process_start(attempt["worker_pid"]) == attempt["worker_start"]

    def require_alive(self, server):
        if not self.owned(server["attempt"]) or not self.worker_alive(server["attempt"]):
            attempt = server["attempt"]
            reason = self.record_server_evidence(attempt, "exit", "vLLM exited during the job")
            raise ServerDown(reason)



def run_child(command, env, path, server_manager, server, timeout):
    with path.open("xb") as log:
        child = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log,
                                 stderr=subprocess.STDOUT, start_new_session=True)
        deadline = monotonic() + timeout
        try:
            while child.poll() is None:
                server_manager.manifest.tick()
                server_manager.require_alive(server)
                if monotonic() >= deadline:
                    raise RuntimeError("benchmark exceeded its time limit")
                sleep(1)
            server_manager.require_alive(server)
            return child.returncode
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGTERM)
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()


def read_point(path):
    with path.open(encoding="utf-8", newline="") as file:
        row, = csv.DictReader(file)
    return row


def numeric(row, field):
    try:
        value = float(row.get(field, ""))
    except (ValueError, TypeError):
        return None
    return value if math.isfinite(value) else None


def eligible_point(point):
    return bool(point and point.get("valid") == "True" and not point.get("invalid_reason"))


REPEAT_SPREAD_LIMIT = 0.10


def crosscheck_metrics(ours, native):
    def compare(left, right, limit):
        return compare_metric(left, right, limit, ("ours", "vllm_bench_serve"))

    if not eligible_point(ours) or native.get("failed", 0):
        return {"verdict": "INCONCLUSIVE", "reason": "invalid workload"}
    throughput = compare(numeric(ours, "req_per_s"), numeric(native, "request_throughput"), THROUGHPUT_LIMIT)
    samples = (numeric(ours, "ttft_samples_client"), numeric(native, "completed"))
    if any(count is None or count < MIN_P95_REQUESTS for count in samples):
        ttft = {"status": "low n"}
    else:
        seconds = numeric(ours, "ttft_p95_s_client")
        ttft = compare(seconds * 1000 if seconds is not None else None, numeric(native, "p95_ttft_ms"), TTFT_LIMIT)
    statuses = {throughput["status"], ttft["status"]}
    verdict = "FAIL" if "FAIL" in statuses else "PASS" if statuses == {"PASS"} else "INCONCLUSIVE"
    return {"verdict": verdict, "throughput_req_per_s": throughput, "ttft_p95_ms": ttft,
            "ttft_samples": {"ours": samples[0], "vllm_bench_serve": samples[1]}}


def repeat_metrics(points, keys):
    eligible = [point for point in points if eligible_point(point)]
    result = {}
    for key in keys:
        usable = eligible
        if "_p95_" in key:
            sample_field = {"ttft": "ttft_samples_client", "itl": "itl_samples_client",
                            "e2e": "completed"}[key.split("_")[0]]
            usable = [p for p in eligible if (numeric(p, sample_field) or 0) >= MIN_P95_REQUESTS]
        stats = summarize([numeric(p, key) for p in usable]) if usable else dict.fromkeys(("median", "min", "max"))
        mid = stats["median"]
        spread = (stats["max"] - stats["min"]) / mid if mid is not None and mid > 0 else None
        status = "low n" if "_p95_" in key and eligible and not usable else "insufficient trials"
        if len(usable) >= 3 and spread is not None:
            status = "unstable" if spread > REPEAT_SPREAD_LIMIT else "stable"
        result[key] = dict(stats, eligible_trials=len(usable), spread_ratio=spread, status=status)
    return result


def output_json(path, value):
    with path.open("x", encoding="utf-8") as file:
        json.dump(value, file, indent=2, allow_nan=False)
        file.write("\n")


def wait_idle(manager, server):
    key = os.environ.get("OPS_API_KEY")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    deadline = monotonic() + 600
    while monotonic() < deadline:
        manager.manifest.tick()
        manager.require_alive(server)
        try:
            with urlopen(Request(server["base"] + "/metrics", headers=headers), timeout=5) as response:
                metrics = parse_metrics(response.read().decode())
            if all(scalar(metrics, GAUGE[name]) == 0 for name in ("running", "waiting")):
                return True
        except OSError:
            pass
        sleep(1)
    return False


def native_command(step, server, directory, duration, rate, cache_salt):
    prompts = max(step.level or 1, math.ceil(rate * duration))
    command = [
        "vllm", "bench", "serve", "--backend", "openai", "--base-url", server["base"],
        "--model", MODEL, "--dataset-name", "random", "--random-input-len", str(step.shape[0]),
        "--random-output-len", str(step.shape[1]), "--random-range-ratio", "0",
        "--extra-body", json.dumps({"cache_salt": cache_salt}),
        "--num-prompts", str(prompts), "--seed", "7", "--ignore-eos", "--disable-tqdm", "--save-result",
        "--result-dir", str(directory), "--result-filename", "vllm.json",
        "--percentile-metrics", "ttft,tpot,e2el", "--metric-percentiles", "50,95",
    ]
    if step.level:
        return command + ["--request-rate", "inf", "--max-concurrency", str(step.level)]
    return command + ["--request-rate", str(rate), "--burstiness", "1"]


class Queue:
    def __init__(self, manifest, server, dry):
        self.manifest = manifest
        self.server = server
        self.dry = dry
        self.jobs = manifest.data["jobs"]

    def rate_for(self, step):
        best = self.openloop_baseline["shapes"].get(step.tag, {}).get("req_per_s")
        rate = best * step.percent / 100 if best else None
        if not rate or rate <= 0:
            raise ValueError(f"No usable closed-loop request rate for {step.key}")
        return rate

    def crosscheck_arm(self, step, server, directory, env, seconds):
        env.update(offline_model_env())
        if not wait_idle(self.server, server):
            raise RuntimeError("not drained")
        count = prompt_count(step.level, self.dry)
        cache_salt = str(directory.resolve())
        if step.arm == "ours":
            command = [sys.executable, "-m", "bench.crosscheck",
                       "--base", server["base"], "--model", MODEL,
                       "--shape", *map(str, step.shape), "--concurrency", str(step.level),
                       "--count", str(count), "--out", str(directory), "--cache-salt", cache_salt,
                       "--corpus", str(self.crosscheck_corpora[step.key])]
        else:
            ours = self.manifest.result_dir("crosscheck", Step(step.shape, step.level, "ours").key)
            command = matched_native_command(server["base"], MODEL, step.shape[1], step.level,
                                             ours / "corpus.jsonl", count, directory, cache_salt)
            if os.environ.get("OPS_API_KEY"):
                env["OPENAI_API_KEY"] = os.environ["OPS_API_KEY"]
        attempt = server["attempt"]
        attempt["pending_drain"] = True
        self.manifest.save()
        code = run_child(command, env, directory / "run.log", self.server, server, seconds + 1250)
        attempt["pending_drain"] = not wait_idle(self.server, server)
        if code or attempt["pending_drain"]:
            raise RuntimeError(f"cross-check {step.arm} exited {code} or did not drain; see run.log")
        filename = "client_summary.json" if step.arm == "ours" else "vllm.json"
        result = json.loads((directory / filename).read_text(encoding="utf-8"))
        if result["completed"] <= 0:
            raise RuntimeError(f"cross-check {step.arm} completed zero requests")
        if "guidellm-check" in self.jobs and step.level == 64:
            output_json(directory / "server_summary.json", {"ready_file": server["ready_file"], "pid": server["pid"]})

    def guidellm_arm(self, step, server, directory, env, seconds):
        ours = self.manifest.result_dir("crosscheck", Step(step.shape, step.level, "ours").key)
        native = self.manifest.result_dir("crosscheck", Step(step.shape, step.level, "vllm").key)
        identity = {"ready_file": server["ready_file"], "pid": server["pid"]}
        if not all(path and json.loads((path / "server_summary.json").read_text(encoding="utf-8")) == identity
                   for path in (ours, native)):
            raise RuntimeError("GuideLLM requires both matched arms from the current vLLM server")
        expected = prompt_count(step.level, self.dry)
        corpus_hash = guide_corpus(ours / "corpus.jsonl", directory / "corpus.json", step.shape, expected)
        ours_data = json.loads((ours / "client_summary.json").read_text(encoding="utf-8"))
        native_data = json.loads((native / "vllm.json").read_text(encoding="utf-8"))
        if any(data.get("corpus_sha256") != corpus_hash for data in (ours_data, native_data)):
            raise RuntimeError("GuideLLM cross-check corpus hash mismatch")
        if not wait_idle(self.server, server):
            raise RuntimeError("not drained")
        env.update(offline_model_env())
        env.pop("GUIDELLM__SPEC__BACKEND__API_KEY", None)
        if os.environ.get("OPS_API_KEY"):
            env["GUIDELLM__SPEC__BACKEND__API_KEY"] = os.environ["OPS_API_KEY"]
        attempt = server["attempt"]
        attempt["pending_drain"] = True
        self.manifest.save()
        cache_salt = f"guidellm-check-{step.key}:{directory.resolve()}"
        command = guide_command(server["base"], MODEL, step.shape[1], step.level, expected,
                                directory, self.dry, cache_salt)
        cache_start = log_offset(server["log"])
        code = run_child(command, env, directory / "run.log", self.server, server, seconds + 60)
        peak = window_peak_pct(server["log"], cache_start, log_offset(server["log"]))
        attempt["pending_drain"] = not wait_idle(self.server, server)
        if code or attempt["pending_drain"]:
            raise RuntimeError(f"GuideLLM exited {code} or did not drain; see run.log")
        guide = parse_guide(directory / "guidellm.json")
        reused = has_prefix_reuse(peak)
        guide.update(cache_salt=cache_salt, prefix_cache_hit_peak_pct=peak, valid=not reused,
                     invalid_reason=PREFIX_CACHE_REASON if reused else "")
        result = guide_comparison(ours_data, native_data, guide, expected)
        output_json(directory / "pair_summary.json", {
            "concurrency": step.level, "shape": list(step.shape), "planned_requests": expected,
            "corpus_sha256": corpus_hash, "guidellm_version": GUIDELLM_VERSION, **result})

    def attempt_step(self, job, step, server, directory):
        seconds = seconds_for(step, self.dry)
        warmup = warmup_for(self.dry, step)
        selector = os.environ.get("CUDA_VISIBLE_DEVICES", "0")
        if not selector.isdecimal():
            selector = server["gpu_index"]
        env = dict(os.environ, PIP_USER="0", GPU_INDEX=server["gpu_index"], CUDA_VISIBLE_DEVICES=selector,
                   FORCE=force_value(self.manifest))
        commit = self.manifest.data["settings"]["commit"]
        attempt = server["attempt"]
        if job == "crosscheck":
            self.crosscheck_arm(step, server, directory, env, seconds)
            return
        if job == "guidellm-check":
            self.guidellm_arm(step, server, directory, env, seconds)
            return
        previous_not_drained = attempt["pending_drain"]
        if job in ("gateway", *CONTROL_JOBS):
            wait_gateway_port(self.manifest)
            records = directory / "gateway-processes"
            records.mkdir()
            env["GATEWAY_ACCEPTANCE_PID_DIR"] = str(records)
        if job in CONTROL_JOBS:
            env.pop("CONTROL", None)  # Always run all three modes in the queue.
            env.update(OUT=str(directory / "controls"), GATEWAY_ACCEPTANCE_SERVER=server["ready_file"],
                       DRY_RUN=str(int(self.dry)), GIT_COMMIT=commit, GATEWAY_ACCEPTANCE_JOB=job,
                       CONTROL_DURATION=str(30 if self.dry else CONTROL_DURATION),
                       CONTROL_WARMUP=str(1 if self.dry else CONTROL_WARMUP))
            attempt["pending_drain"] = True
            self.manifest.save()
            code = run_child(["bash", "b200/gateway_controls.sh"], env, directory / "run.log",
                             self.server, server, seconds + CONTROL_ARMS * 1250)
            attempt["pending_drain"] = not wait_idle(self.server, server)
            if code or attempt["pending_drain"]:
                raise RuntimeError(f"gateway controls exited {code} or did not drain; see run.log")
            return
        cache_salt = f"{job}-{step.key}:{directory.resolve()}"
        native = job == "openloop"
        if native:
            env.update(offline_model_env())
            if not wait_idle(self.server, server):
                raise RuntimeError("not drained")
            rate = self.rate_for(step)
            command = native_command(step, server, directory, seconds, rate, cache_salt)
            if os.environ.get("OPS_API_KEY"):
                env["OPENAI_API_KEY"] = os.environ["OPS_API_KEY"]
            output_json(directory / "workload.json", {"duration_target_s": seconds, "rate": rate,
                                                        "command": command, "cache_salt": cache_salt})
        elif job == "gateway":
            env.update(CONTROL="none", OUT=str(directory), GATEWAY_ACCEPTANCE_SERVER=server["ready_file"],
                       GATEWAY_ACCEPTANCE_RATE=str(step.level), GATEWAY_ACCEPTANCE_ARM=step.arm,
                       GATEWAY_ACCEPTANCE_DURATION=str(seconds), GATEWAY_ACCEPTANCE_WARMUP=str(warmup),
                       GATEWAY_ACCEPTANCE_PREVIOUS_NOT_DRAINED=str(int(previous_not_drained)))
            command = ["bash", "b200/gateway_acceptance.sh"]
        else:
            command = [sys.executable, "-m", "b200.loadtest", "--base", server["base"], "--model", MODEL,
                       "--levels", str(step.level), "--prompt-len", str(step.shape[0]),
                       "--max-tokens", str(step.shape[1]), "--duration", str(seconds),
                       "--warmup", str(warmup), "--seed", str(7 + step.repeat),
                       "--vllm-pid", str(server["pid"]), "--vllm-log", server["log"],
                       "--stream", "--cache-salt", cache_salt, "--out", str(directory / "point.csv")]
            if previous_not_drained:
                command.append("--previous-not-drained")
        # A process interruption can leave requests behind even without a CSV.
        attempt["pending_drain"] = True
        self.manifest.save()
        print(f"{job} {step.key} | {directory}", flush=True)
        cache_start = log_offset(server["log"]) if native else None
        code = run_child(command, env, directory / "run.log", self.server, server, seconds + warmup + 1250)
        if native:
            peak = window_peak_pct(server["log"], cache_start, log_offset(server["log"]))
            reused = has_prefix_reuse(peak)
            output_json(directory / "prefix_cache_summary.json",
                        {"git_commit": commit, "cache_salt": cache_salt, "prefix_cache_hit_peak_pct": peak,
                         "valid": not reused, "invalid_reason": PREFIX_CACHE_REASON if reused else ""})
            if code:
                raise RuntimeError(f"vLLM benchmark exited {code}; see run.log")
            result = json.loads((directory / "vllm.json").read_text(encoding="utf-8"))
            if result["completed"] <= 0:
                raise RuntimeError("vLLM benchmark completed zero requests")
            attempt["pending_drain"] = not wait_idle(self.server, server)
            if attempt["pending_drain"]:
                raise RuntimeError("not drained")
        else:
            if code not in (0, 2):
                raise RuntimeError(f"load test exited {code}; see run.log")
            filename = f"{step.level}-{step.arm}.csv" if job == "gateway" else "point.csv"
            summary = directory / (Path(filename).stem + "_summary.json")
            data = json.loads(summary.read_text(encoding="utf-8"))
            data["git_commit"] = commit
            write_state_file(summary, json.dumps(data, indent=2) + "\n")
            point = read_point(directory / filename)
            if point["status"] != "complete":
                raise RuntimeError("load test did not emit a complete point")
            attempt["pending_drain"] = point["drained"] != "True"

    def run_step(self, job, step):
        entries = self.jobs[job]["steps"]
        entry = entries.setdefault(step.key, {"status": "pending", "attempts": []})
        if step.arm == "warmup":
            entry.update(warmup=True, scored=False)
        if entry["status"] == "completed":
            return
        if job in CONTROL_JOBS and entry["attempts"]:
            raise RuntimeError("control bracket already attempted; see recorded attempt")
        while True:
            self.manifest.current = {"job": job, "key": step.key,
                                     "shape": f"{step.shape[0]}:{step.shape[1]}",
                                     "level": step.level or f"{step.percent}% open loop"}
            self.manifest.save()
            server = self.server.acquire()
            parent = self.manifest.out / job / step.key
            parent.mkdir(parents=True, exist_ok=True)
            directory = Path(mkdtemp(prefix=f"attempt-{len(entry['attempts']) + 1:02}-", dir=parent))
            path = str(directory.relative_to(self.manifest.out))
            attempt = {"directory": path, "status": "running", "started_at": stamp()}
            self.manifest.current["started_at"] = attempt["started_at"]
            entry["attempts"].append(attempt)
            entry["status"] = "running"
            self.manifest.save()
            try:
                self.attempt_step(job, step, server, directory)
            except ServerDown as exc:
                attempt.update(status="failed", reason=str(exc), finished_at=stamp())
                entry["status"] = "failed"
                self.manifest.save()
                if job in CONTROL_JOBS:
                    raise RuntimeError(f"{step.key}: {exc} [{path}]") from exc
                continue
            except Exception as exc:
                reason = f"{step.key}: {exc} [{path}]"
                attempt.update(status="failed", reason=reason, finished_at=stamp())
                entry["status"] = "failed"
                self.manifest.save()
                raise RuntimeError(reason) from exc
            attempt.update(status="completed", finished_at=stamp())
            entry.update(status="completed", result=path)
            self.manifest.save()
            return

    def summarize_job(self, job, steps):
        base = self.manifest.out / job
        base.mkdir(parents=True, exist_ok=True)
        directory = Path(mkdtemp(prefix="report-", dir=base))
        self.jobs[job]["summary"] = str(directory.relative_to(self.manifest.out))
        self.manifest.save()
        commit = self.manifest.data["settings"]["commit"]
        if job in CONTROL_JOBS:
            output_json(directory / "controls_summary.json", {
                "git_commit": commit, "result": self.jobs[job]["steps"][steps[0].key]["result"]})
        elif job == "sweep":
            for tag in dict.fromkeys(step.tag for step in steps):
                rows = [read_point(self.manifest.result_dir(job, step.key) / "point.csv")
                        for step in steps if step.tag == tag]
                with (directory / f"points_{tag}.csv").open("x", encoding="utf-8", newline="") as file:
                    writer = csv.DictWriter(file, fieldnames=list(rows[0]))
                    writer.writeheader()
                    writer.writerows(rows)
        elif job == "gateway":
            directories = {}
            for step in steps:
                directories.setdefault(step.level, {})[step.arm] = self.manifest.result_dir(job, step.key)
            brackets = {name: self.jobs.get(control, {}).get("status") == "completed"
                        for name, control in CONTROL_BRACKETS.items()}
            verdict = gateway_report(directory, self.manifest.data["settings"]["commit"],
                                     directories, seconds_for(next(step for step in steps if step.arm in ARMS), self.dry),
                                     brackets=brackets)
            self.jobs[job]["verdict"] = verdict
            if verdict == "FAIL":
                raise RuntimeError(f"gateway acceptance failed; see {directory / 'acceptance.json'}")
        elif job == "crosscheck":
            rows = []
            for step in steps:
                ours_dir = self.manifest.result_dir(job, Step(step.shape, step.level, "ours").key)
                ours = json.loads((ours_dir / "client_summary.json").read_text(encoding="utf-8"))
                theirs = json.loads((self.manifest.result_dir(job, step.key) / "vllm.json").read_text(encoding="utf-8"))
                if ours["corpus_sha256"] != theirs.get("corpus_sha256"):
                    comparison = {"verdict": "INCONCLUSIVE", "reason": "cross-check corpus hash mismatch"}
                elif str(ours.get("corpus_count")) != str(theirs.get("corpus_count")):
                    comparison = {"verdict": "INCONCLUSIVE", "reason": "cross-check corpus count mismatch"}
                elif theirs["completed"] + theirs["failed"] != ours["planned_requests"]:
                    comparison = {"verdict": "INCONCLUSIVE", "reason": "cross-check request count mismatch"}
                else:
                    comparison = crosscheck_metrics(ours, theirs)
                    if ours.get("invalid_reason"):
                        comparison.update(reason=ours["invalid_reason"],
                                          client_request_failures=ours.get("request_failures", {}))
                rows.append({"concurrency": step.level, **comparison})
            verdicts = {row["verdict"] for row in rows}
            verdict = "FAIL" if "FAIL" in verdicts else "PASS" if verdicts == {"PASS"} else "INCONCLUSIVE"
            output_json(directory / "comparison_summary.json",
                        {"git_commit": commit, "load_mode": "closed-loop", "verdict": verdict, "rows": rows})
            self.jobs[job]["verdict"] = verdict
            if verdict == "FAIL":
                raise RuntimeError(f"vLLM crosscheck outside tolerance; see {directory / 'comparison_summary.json'}")
        elif job == "guidellm-check":
            evidence = self.manifest.result_dir(job, steps[0].key) / "pair_summary.json"
            row = json.loads(evidence.read_text(encoding="utf-8"))
            output_json(directory / "comparison_summary.json",
                        {"git_commit": commit, "load_mode": "closed-loop", "verdict": row["verdict"],
                         "guidellm_version": GUIDELLM_VERSION,
                         "caveats": ["GuideLLM uses its own readiness and metric timing; warmup differs."],
                         "rows": [row]})
            self.jobs[job]["verdict"] = row["verdict"]
            if row["failed_pairs"]:
                guide = row["clients"]["guidellm"]
                reason = guide["invalid_reason"] or "outside tolerance"
                raise RuntimeError(f"GuideLLM cross-check {reason}: " + ", ".join(row["failed_pairs"]))
        elif job == "repeats":
            rows = []
            for shape, level in dict.fromkeys((step.shape, step.level) for step in steps):
                points = [read_point(self.manifest.result_dir(job, step.key) / "point.csv")
                          for step in steps if (step.shape, step.level) == (shape, level)]
                keys = ("ttft_p95_s_client", "itl_p95_s_client", "e2e_p95_s_client",
                        "out_tok_per_s_client", "req_per_s", "preemptions")
                rows.append({"shape": list(shape), "level": level, "trials": len(points),
                             "valid_trials": sum(eligible_point(point) for point in points),
                             "beyond_kv_capacity": points[0]["beyond_kv_capacity"] or None,
                             "arms": [{"cache_salt": point.get("cache_salt"),
                                       "prefix_cache_hit_peak_pct": numeric(point, "prefix_cache_hit_peak_pct"),
                                       "valid": eligible_point(point), "invalid_reason": point.get("invalid_reason")}
                                      for point in points],
                             "metrics": repeat_metrics(points, keys)})
            output_json(directory / "repeats_summary.json", {"git_commit": commit, "load_mode": "closed-loop", "rows": rows})
        else:
            output_json(directory / "openloop_summary.json", {"git_commit": commit,
                        "baseline_source_commit": self.openloop_baseline["source_commit"],
                        "load_mode": "open-loop",
                        "steps": [s.key for s in steps],
                        "arms": {s.key: json.loads((self.manifest.result_dir(job, s.key) /
                                                  "prefix_cache_summary.json").read_text(encoding="utf-8"))
                                 for s in steps}})
            for step in steps:
                path = self.manifest.result_dir(job, step.key)
                # Each timed Poisson result remains under its immutable attempt.
                print(f"{step.key}: {path / 'vllm.json'}", flush=True)

    def run_job(self, job):
        if job == "guidellm-check":
            self.jobs[job]["guidellm_version"] = GUIDELLM_VERSION
        steps = steps_for(job, self.dry)
        if job in CONTROL_JOBS and not (ROOT / "b200/gateway_controls.sh").is_file():
            raise RuntimeError("gateway_controls.sh is unavailable; requires Task 2")
        if job == "openloop":
            self.openloop_baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
            rates = {step.tag: self.openloop_baseline["shapes"].get(step.tag, {}).get("req_per_s")
                     for step in steps if step.percent == 50}
            skipped = [tag for tag, rate in rates.items() if rate is None]
            if skipped:
                self.jobs[job]["reason"] = "No usable closed-loop rate for " + ", ".join(skipped)
                steps = [step for step in steps if rates[step.tag] is not None]
            if not steps:
                return "skipped"
        if job == "crosscheck":
            self.crosscheck_corpora = {}
            for step in steps:
                ours = Step(step.shape, step.level, "ours")
                if self.manifest.result_dir(job, ours.key) is not None:
                    continue
                base = self.manifest.out / "crosscheck"
                base.mkdir(parents=True, exist_ok=True)
                corpus = Path(mkdtemp(prefix=f"corpus-{step.level}-", dir=base)) / "corpus.jsonl"
                count = prompt_count(step.level, self.dry)
                make_corpus(corpus, MODEL, step.shape, count)
                read_corpus(corpus, count)
                self.crosscheck_corpora[ours.key] = corpus
        for step in steps:
            if job == "crosscheck":
                self.run_step(job, Step(step.shape, step.level, "ours"))
            self.run_step(job, step)
        if job == "gateway" and "controls-post" in self.jobs:
            self.jobs[job]["bracket_pending"] = True
        else:
            self.summarize_job(job, steps)
        return "completed"

    def run(self):
        save_failed = False

        def safe_save():
            # A full or unwritable disk must end in a controlled, nonzero exit (Q-ST-01).
            nonlocal save_failed
            try:
                self.manifest.save()
            except OSError as exc:
                save_failed = True
                print(f"warning: cannot write queue state: {exc}", file=sys.stderr, flush=True)

        def finalize_gateway(*, ending=False):
            gateway = self.jobs.get("gateway", {})
            post = self.jobs.get("controls-post", {})
            if not gateway.get("bracket_pending") or gateway["status"] != "completed":
                return
            if not ending and post.get("status") not in ("completed", "failed", "skipped"):
                return
            try:
                self.summarize_job("gateway", steps_for("gateway", self.dry))
            except (OSError, KeyError, RuntimeError, ValueError) as exc:
                gateway.update(status="failed", reason=str(exc))
            gateway.pop("bracket_pending")
            safe_save()
            self.manifest.job_finished("gateway", gateway["status"])

        for index, (job, entry) in enumerate(self.jobs.items()):
            if entry["status"] == "completed":
                print(f"{job}: already complete", flush=True)
                finalize_gateway()
                continue
            self.manifest.current = {"job": job}
            entry.update(status="running", reason="")
            try:
                self.manifest.save()
                status = self.run_job(job)
            except ServerUnstable as exc:
                affected = [name for name in tuple(self.jobs)[index:] if self.jobs[name]["status"] != "completed"]
                for name in affected:
                    self.jobs[name].update(status="failed", reason=str(exc))
                safe_save()
                for name in affected:
                    self.manifest.job_finished(name, "failed")
                break
            except (OSError, KeyError, RuntimeError, ValueError) as exc:
                entry.update(status="failed", reason=str(exc))
                print(f"{job}: failed: {exc}", file=sys.stderr, flush=True)
            else:
                entry["status"] = status
            safe_save()
            if not entry.get("bracket_pending"):
                self.manifest.job_finished(job, entry["status"])
            finalize_gateway()
        finalize_gateway(ending=True)
        self.manifest.current = {}
        safe_save()
        return int(save_failed or any(entry["status"] == "failed" for entry in self.jobs.values()))


def force_value(manifest):
    return manifest.data["settings"].get("force", "0")


def git_preflight(allow_unreviewed):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, encoding="utf-8").strip()

    commit = git("rev-parse", "HEAD")
    problems = []
    if git("status", "--porcelain", "--untracked-files=normal"):
        problems.append("working tree is dirty")
    elif os.environ.get("APPROVED_COMMIT") == commit:  # scripts/holiday.sh has checked it, and needs no internet for it now
        return commit, []
    try:
        subprocess.run(["git", "fetch", "origin", "main"], cwd=ROOT, timeout=30, check=True,
                       env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never"),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        problems.append("could not fetch origin main")
    else:
        # FETCH_HEAD identifies this fetch even if origin has a restricted refspec.
        if commit != git("rev-parse", "FETCH_HEAD"):
            problems.append("HEAD differs from origin/main")
    if problems and not allow_unreviewed:
        raise ValueError("; ".join(problems) + " (explicit override: --allow-unreviewed)")
    return commit, problems


class QueueLog:
    def __init__(self, console, file):
        self.console = console
        self.file = file

    def write(self, text):
        self.file.write(text)
        self.file.flush()
        return self.console.write(text)

    def flush(self):
        self.file.flush()
        self.console.flush()


def run_functional(manifest, server):
    from b200.functional_checks import collect_checks

    try:
        manifest.current = {"job": "server-smoke"}
        manifest.save()
        active = server.acquire()
        command = [sys.executable, "-m", "b200.functional_checks", active["base"], str(manifest.out)]
        code = run_child(command, os.environ.copy(), manifest.out / "functional.log", server, active, 600)
        checks = collect_checks(manifest.out)
        return int(code != 0 or not all(checks.get(job, (False,))[0] for job in manifest.data["jobs"]))
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Functional check stopped: {exc}", file=sys.stderr)
        return 1
    finally:
        checks = collect_checks(manifest.out)
        if not checks and server.attempts:
            attempt = server.attempts[-1]
            evidence = Path(attempt["directory"]) / attempt.get("start_evidence", "launcher.log")
            checks["server-smoke"] = (False, str(evidence), attempt.get("reason", "startup interrupted"))
        functional_mode.report(manifest.out, checks)
        for job, entry in manifest.data["jobs"].items():
            passed, evidence, reason = checks.get(job, (False, "queue.log", "check did not run"))
            entry.update(status="completed" if passed else "failed", reason=reason, evidence=evidence)
        manifest.current = {}
        manifest.save()


def execute_queue(manifest, server, dry):
    try:
        if manifest.functional:
            return run_functional(manifest, server)
        return Queue(manifest, server, dry).run()
    except KeyboardInterrupt:
        print("Functional queue stopped; cleaning up." if manifest.functional else
              "Queue interrupted; completed steps remain resumable.", file=sys.stderr)
        return 130
    finally:
        if server.attempts:
            server.stop(server.attempts[-1])
            manifest.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", nargs="+", metavar="NAME_OR_FILE",
                        help="ordered job names, or a single queue file")
    parser.add_argument("--out", type=Path, default=os.environ.get("OUT"))
    parser.add_argument("--plan", action="store_true", help="print the plan without touching vLLM or results")
    parser.add_argument("--allow-unreviewed", action="store_true",
                        help="allow a dirty tree or HEAD differing from origin/main")
    args = parser.parse_args()
    dry = os.environ.get("DRY_RUN") == "1"
    functional = os.environ.get("FUNCTIONAL") == "1"
    batch = os.environ.get("MAX_BATCHED_TOKENS", "")
    try:
        if functional:
            if args.jobs is not None:
                raise ValueError("Functional mode uses the fixed b200/queues/functional.txt job list")
            mode_settings = functional_mode.settings(os.environ)
            jobs = functional_mode.queue(ROOT / "b200/queues/functional.txt")
        elif args.jobs is None:
            jobs = read_jobs(ROOT / "b200/queues/tonight.txt")
        elif len(args.jobs) == 1 and args.jobs[0] not in JOBS:
            jobs = read_jobs(Path(args.jobs[0]))
        else:
            jobs = validate_jobs(args.jobs, "--jobs")
        if batch and (not batch.isascii() or not batch.isdecimal() or int(batch) <= 0):
            raise ValueError("MAX_BATCHED_TOKENS must be a positive integer")
        port = int(os.environ.get("PORT", "8000"))
        if not 0 < port < 65536 or port == 8001:
            raise ValueError("The vLLM port must be valid and distinct from gateway port 8001")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.plan:
        if functional:
            print(functional_mode.HEADER)
            print("\n".join(jobs))
            print(f"Time box: {mode_settings['func_max_minutes']} min, also capped at 17:30 IST")
            return 0
        print_plan(jobs, dry, batch)
        return 0
    if sys.platform != "linux":
        parser.error("Execute the queue on the DGX. Use --plan for a local preview.")
    # The same night's queue retains its default path across IST midnight.
    date = (datetime.now(timezone(timedelta(hours=5, minutes=30))) - timedelta(hours=12)).date()
    suffix = "-dry-run" if dry else ""
    out = (args.out or Path.home() / "sweeps" / f"night-{date}{suffix}").expanduser().resolve()
    def preflight_timeout(signum, frame):
        raise TimeoutError("Functional preflight exceeded the time box")

    try:
        if functional:
            if args.out is None or not out.name.startswith("functional-") or out.exists():
                raise ValueError("Functional mode requires a fresh functional-* output directory")
            stop_at = monotonic() + functional_mode.usable_seconds(mode_settings["func_max_minutes"])
            if not functional_mode.trace_path(ROOT).is_file():
                raise ValueError("missing BurstGPT trace: set FUNC_BURSTGPT_DATA to the verified CSV")
            os.environ["OPS_PUBLISH"] = "0"
        elif out.name.startswith("functional-"):
            raise ValueError("Functional output directories are reserved for FUNCTIONAL=1")
        if functional:
            signal.signal(signal.SIGALRM, preflight_timeout)
            signal.setitimer(signal.ITIMER_REAL, max(0.001, stop_at - monotonic()))
        try:
            dependency_preflight(jobs, MODEL)
            commit, problems = git_preflight(args.allow_unreviewed)
        finally:
            if functional:
                signal.setitimer(signal.ITIMER_REAL, 0)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        parser.error(str(exc))
    force = "1" if os.environ.get("FORCE") == "1" else "0"
    settings = {"force": force, "dry_run": dry, "batch_tokens": batch, "port": port,
                "gpu_selector": os.environ.get("CUDA_VISIBLE_DEVICES", "0"), "model": MODEL,
                "commit": commit}

    if functional:
        settings.update(mode_settings)

    def interrupt(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    print(f"Night queue output: {out}", flush=True)
    with queue_lock(out), (out / "queue.log").open("a", encoding="utf-8") as log, \
            redirect_stdout(QueueLog(sys.stdout, log)), redirect_stderr(QueueLog(sys.stderr, log)), \
            Notifications(out) as notifications:
        print(f"Queue Git commit: {commit}", flush=True)
        if force == "1":
            print("WARNING: FORCE=1 bypasses the GPU memory check", file=sys.stderr, flush=True)
        if args.allow_unreviewed:
            print("WARNING: --allow-unreviewed enabled (" + ("; ".join(problems) or "clean main") + ")",
                  file=sys.stderr, flush=True)
        manifest = Manifest(out, jobs, settings, notifications)
        server = SharedServer(manifest, port, batch)
        if functional:
            manifest.stop_at = stop_at
        return execute_queue(manifest, server, dry)


if __name__ == "__main__":
    raise SystemExit(main())
