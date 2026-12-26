"""Collect the separately approved F1 confirmation grid; no model scoring."""
import argparse
import csv
from dataclasses import asdict, dataclass
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import random
import signal
import subprocess
import sys

from b200.clean_cells import choose
from b200.loadtest import parse_kv_cache_tokens, request_csv
from b200.prefix_cache import PREFIX_CACHE_LIMIT_PCT, PREFIX_CACHE_REASON, has_prefix_reuse
from b200.night_queue import (
    MIN_P95_REQUESTS, MODEL, ROOT, SharedServer, eligible_point, git_preflight,
    numeric, process_start, read_point, run_child, sleep, stamp, monotonic,
    wait_idle, write_state_file,
)


NEW = ((384, 96), (896, 192), (1536, 320))
ANCHORS = ((256, 64), (256, 512), (2048, 64), (2048, 512))
FRESH = ((512, 128), (768, 384), (1024, 64), (1280, 640), (1792, 384))  # tier C: shapes never measured before
FRESH_SEED = 31
# Tier D (docs/evidence/phase2_prereg.md): conditions outside the validated region, plus two in-region controls.
OOD_SHAPES = ((3072, 256), (3584, 128), (2048, 1536), (512, 2048), (128, 128), (64, 512))  # prompt or output outside 256..2048 / 64..640
OOD_LOADS = (((1024, 64), 3.0), ((768, 384), 3.0))  # in-region shapes at 3x the KV capacity
CONTROLS = (((2048, 64), 0.5), ((256, 512), 0.5))  # historical shapes, well inside the region
D_SEED = 47
# Tier E (docs/evidence/f2_v2_prereg.md): five shapes never measured, inside the validated region, for the F2 v2 test.
E_SHAPES = ((384, 256), (640, 512), (1152, 128), (1536, 576), (2048, 256))
E_SEED = 53
# Tier F (docs/evidence/f2_v3_prereg.md): five shapes never measured, inside the fit region (prompt 384..2048, output 64..640), for the F2 v3 test.
F_SHAPES = ((2048, 576), (384, 640), (1024, 448), (1792, 192), (768, 256))
F_SEED = 59
# Tier G (docs/evidence/open_loop_prereg.md): random (Poisson) arrivals instead of a fixed number in flight.
# Shape -> highest closed-loop requests per second. The first four are F1's own shapes; the last two stay sealed.
OPEN_LOOP = {(256, 64): 27.25, (256, 512): 12.43, (2048, 64): 5.04, (2048, 512): 3.21, (1024, 256): 6.35, (512, 128): 12.70}
OPEN_FRACTIONS = (0.2, 0.4, 0.6, 0.8, 0.9)
G_SEED = 61
# Tier H (docs/evidence/f2_new_shapes_prereg.md): random arrivals on three shapes never measured, for F2 v4.
F2_LOOP = {(704, 96): 14.62, (1088, 576): 4.65, (1920, 128): 5.29}  # highest simulated closed-loop requests per second
F2_FRACTIONS = (0.3, 0.5, 0.7, 0.9)
H_SEED = 67
# Tier I (docs/evidence/f2_light_prereg.md): fixed clients at light load. Every shape runs twice, the second time with one more prompt token.
PAIRS = {(704, 544): 26, (1088, 512): 18, (448, 96): 238, (704, 192): 166, (1216, 96): 84, (1280, 544): 76, (1600, 576): 82, (832, 544): 12}
I_SEED = 71
# Tier J (docs/evidence/j11_prereg.md): 18 new shapes, half of the cells with random arrivals. scripts/j11_draw.py drew the file.
CELLS_J = ROOT / "configs/j11_cells.json"
# Tier K (docs/evidence/f2_v5_prereg.md): 24 new shapes, each with its own random arrivals. scripts/j12_draw.py drew the file.
CELLS_K = ROOT / "configs/j12_cells.json"
MIN_OPEN_LOOP_REQUESTS = 100  # The slowest tier G cell gets only 160 arrivals; a closed-loop cell needs 200.
RATIOS = tuple(map(Fraction, ("0.5", "0.75", "1.0", "1.5", "2.0")))
SHARED_BAND_MIB = 400
CLEAN_KV_TOKENS = 443_536  # Startup KV cache of this server (max_num_seqs 2048) in tiers C and E.
WARMUP = 30
MEASUREMENT = 240
BATCH_TOKENS = "8192"
SHUTDOWN_WAIT = 120
F3_TIMEOUT = 2400
INTERFERENCE_TIMEOUT = 3600
STALL_TIMEOUT = 900


@dataclass(frozen=True)
class Cell:
    shape: tuple[int, int]
    seed: int
    ratio: float
    concurrency: int
    capacity: float
    rate: float | None = None  # Requests per second, for random arrivals.

    @property
    def key(self):
        prompt, output = self.shape
        if self.rate:
            return f"p{prompt}_o{output}-rate{self.rate:g}-seed{self.seed}"
        return f"p{prompt}_o{output}-c{self.concurrency}-seed{self.seed}"


def schedule(tokens, tier):
    if type(tokens) is not int or tokens <= 0:
        raise ValueError("startup KV token count must be a positive integer")
    if tier not in ("A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K"):
        raise ValueError("unknown tier")
    if tier in ("J", "K"):
        drawn = json.loads((CELLS_J if tier == "J" else CELLS_K).read_text(encoding="utf-8"))
        cells = [Cell(tuple(c["shape"]), c.get("seed", drawn["seed"]), c["ratio"], c["clients"] or 1, tokens / sum(c["shape"]), c["rate"]) for c in drawn["cells"]]
        random.Random(drawn["seed"]).shuffle(cells)
        return cells
    if tier == "I":
        cells = [Cell((prompt + extra, output), I_SEED, clients * (prompt + extra + output) / tokens, clients, tokens / (prompt + extra + output))
                 for (prompt, output), clients in PAIRS.items() for extra in (0, 1)]
        random.Random(I_SEED).shuffle(cells)
        return cells
    if tier in ("G", "H"):
        most_per_shape, fractions, seed = (OPEN_LOOP, OPEN_FRACTIONS, G_SEED) if tier == "G" else (F2_LOOP, F2_FRACTIONS, H_SEED)
        # The number in flight follows from the arrivals, so `concurrency` is only a label here.
        cells = [Cell(shape, seed, fraction, 1, float(Fraction(tokens, sum(shape))), round(fraction * most, 2))
                 for shape, most in most_per_shape.items() for fraction in fractions]
        random.Random(seed).shuffle(cells)
        return cells
    if tier == "D":
        plan = [(shape, Fraction(1)) for shape in OOD_SHAPES] + [(s_, Fraction(str(r))) for s_, r in OOD_LOADS + CONTROLS]
        cells = []
        for shape, ratio in plan:
            capacity = Fraction(tokens, sum(shape))
            level = max(1, math.floor(ratio * capacity + Fraction(1, 2)))
            cells.append(Cell(shape, D_SEED, float(ratio), level, float(capacity)))
        random.Random(D_SEED).shuffle(cells)
        return cells
    if tier in ("C", "E", "F"):
        shapes, seed = {"C": (FRESH, FRESH_SEED), "E": (E_SHAPES, E_SEED), "F": (F_SHAPES, F_SEED)}[tier]
        cells = []
        for shape in shapes:
            capacity = Fraction(tokens, sum(shape))
            levels = []
            for ratio in RATIOS:
                target = ratio * capacity
                c = math.ceil(target) if ratio == 2 else math.floor(target + Fraction(1, 2))
                levels.append(max(1, c))
            if len(set(levels)) != len(RATIOS):
                raise ValueError(f"KV rounding collapses levels for {shape}")
            cells.extend(Cell(shape, seed, float(r), c, float(capacity)) for r, c in zip(RATIOS, levels))
        random.Random(seed).shuffle(cells)
        return cells
    cells = []
    for seed in ((7, 19) if tier == "A" else (7, 19, 43)):
        shapes = NEW if tier == "A" else (*ANCHORS, *NEW) if seed == 43 else ANCHORS
        pass_cells = []
        for shape in shapes:
            capacity = Fraction(tokens, sum(shape))
            levels = []
            for ratio in RATIOS:
                target = ratio * capacity
                c = math.ceil(target) if ratio == 2 else math.floor(target + Fraction(1, 2))
                levels.append(max(1, c))
            if len(set(levels)) != len(RATIOS):
                raise ValueError(f"KV rounding collapses levels for {shape}")
            pass_cells.extend(Cell(shape, seed, float(r), c, float(capacity))
                              for r, c in zip(RATIOS, levels))
        if seed == 19:
            pass_cells.reverse()
        elif seed == 43:
            random.Random(seed).shuffle(pass_cells)
        cells.extend(pass_cells)
    return cells


def gpu_query(index, query):
    result = subprocess.run(["nvidia-smi", "-i", str(index), query, "--format=csv,noheader,nounits"],
                            capture_output=True, text=True, timeout=8, check=True)
    return result.stdout.strip()


def gpu_plane(index):
    value = gpu_query(index, "--query-gpu=index,uuid,memory.used,utilization.gpu")
    rows = list(csv.reader(value.splitlines(), skipinitialspace=True))
    if len(rows) != 1:
        raise ValueError("expected one assigned GPU")
    got, gpu_uuid, memory, utilization = rows[0]
    if int(got) != index or not gpu_uuid.startswith("GPU-"):
        raise ValueError("assigned GPU identity mismatch")
    memory, utilization = int(memory), int(utilization)
    if memory < 0 or not 0 <= utilization <= 100:
        raise ValueError("unavailable GPU memory or utilization")
    return gpu_uuid, memory, utilization


class GridManifest:
    def __init__(self, out, settings):
        self.out = out
        self.data = {"schema_version": 1, "status": "INCOMPLETE", "settings": settings,
                     "started_at": stamp(), "server_attempts": [], "cells": {}}
        self.sample_at = 0
        self.current = None
        self.save()

    # Shared server code reads manifest.functional; F1 sweeps are never functional runs.
    functional = False

    def save(self):
        self.data["updated_at"] = stamp()
        write_state_file(self.out / "f1_grid_manifest.json",
                         json.dumps(self.data, indent=2, allow_nan=False) + "\n")

    def plan(self, tokens, cells, max_seqs):
        self.data["kv_cache_tokens"] = tokens
        self.data["cells"] = {c.key: {**asdict(c), "status": "pending"} for c in cells}
        self.data["required_max_seqs"] = max(c.concurrency for c in cells)
        self.save()
        if self.data["required_max_seqs"] > max_seqs:
            raise ValueError(f"grid needs max_num_seqs={self.data['required_max_seqs']}; approved {max_seqs}")

    def sample(self):
        index = self.data["settings"]["gpu_index"]
        gpu_uuid, memory, utilization = gpu_plane(index)
        if gpu_uuid != self.data["settings"]["gpu_uuid"]:
            raise ValueError("assigned GPU identity changed")
        apps = gpu_query(index, "--query-compute-apps=gpu_uuid,pid,used_gpu_memory")
        probe = {"ts": stamp(), "cell": self.current, "gpu_uuid": gpu_uuid,
                 "memory_mib": memory, "util_pct": utilization, "compute_apps": apps.splitlines()}
        with (self.out / "gpu_samples.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(probe) + "\n")
        self.sample_at = monotonic() + 5
        return probe

    def tick(self):
        if monotonic() >= self.sample_at:
            self.sample()

    def record(self, cell, **fields):
        self.data["cells"][cell.key].update(fields)
        self.save()


def shared_baseline():
    """MiB that someone else holds without computing, or None for a GPU of our own (docs/evidence/shared_gpu_amendment.md)."""
    text = os.environ.get("SHARED_BASELINE_MIB")
    if not text:
        return None
    if not text.isdecimal() or not 954 < int(text) <= 24576:  # vLLM's 85% would not fit beside more.
        raise ValueError("SHARED_BASELINE_MIB must be a whole number from 955 to 24576")
    return int(text)


def require_idle(manifest):
    baseline = shared_baseline()
    for number in range(3):
        row = manifest.sample()
        if baseline and (abs(row["memory_mib"] - baseline) > SHARED_BAND_MIB or row["util_pct"] >= 5):
            raise ValueError(f"shared gate failed; requires {baseline} MiB within {SHARED_BAND_MIB} and <5% utilization")
        if not baseline and row["memory_mib"] > 954 or row["util_pct"] >= 5:
            raise ValueError("clean idle gate failed; requires <=954 MiB and <5% utilization")
        if number != 2:
            sleep(5)


def look_for_others(manifest):
    """Between cells our server has nothing to do, so any work on the GPU is someone else's. The sweep goes on, but is not scored."""
    for _ in range(2):
        sleep(5)
        row = manifest.sample()
        if row["util_pct"] >= 5:
            manifest.data.setdefault("others_computed", []).append({key: row[key] for key in ("ts", "cell", "util_pct")})
            manifest.save()


class CleanServer(SharedServer):
    def start(self):
        directory = self.manifest.out / "server"
        directory.mkdir()
        settings = self.manifest.data["settings"]
        env = dict(os.environ, QUEUE_SERVER_ONLY="1", GATEWAY_ACCEPTANCE="0", OUT=str(directory),
                   PORT=str(self.port), PIP_USER="0", MODEL=MODEL, MAX_SEQS=str(settings["max_num_seqs"]),
                   MAX_LEN="4096", GPU_UTIL="0.85", MAX_BATCHED_TOKENS=BATCH_TOKENS,
                   CUDA_VISIBLE_DEVICES=str(settings["gpu_index"]), SHAPES="256:64", LEVELS="64",
                   VLLM_ATTENTION_BACKEND="FLASH_ATTN", VLLM_USE_FLASHINFER_SAMPLER="0")
        env.pop("FORCE", None)
        env.pop("DRY_RUN", None)
        attempt = {"directory": "server", "status": "starting", "started_at": stamp()}
        command = ["bash", "b200/full_sweep.sh"]
        attempt["command"] = command
        with (directory / "launcher.log").open("xb") as log:
            self.process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                            start_new_session=True)
        attempt.update(wrapper_pid=self.process.pid, proc_start=process_start(self.process.pid))
        self.attempts.append(attempt)
        self.manifest.save()
        ready = self.wait_ready(attempt)
        if not ready:
            raise RuntimeError("reviewed F1 server did not become ready")
        return ready

    def stop(self, attempt):
        # vLLM often needs more than 25 s to exit after SIGTERM. Escalate instead of raising,
        # so a slow shutdown after valid data cannot stop the run from reaching COMPLETE.
        if self.owned(attempt):
            os.kill(attempt["wrapper_pid"], signal.SIGTERM)
            deadline = monotonic() + SHUTDOWN_WAIT
            while self.owned(attempt) and monotonic() < deadline:
                sleep(0.25)
            if self.owned(attempt):
                self.stop_functional_worker(attempt)
                if self.owned(attempt):
                    os.kill(attempt["wrapper_pid"], signal.SIGKILL)
        if self.process is not None:
            self.process.poll()


def cell_cache_salt(cell, point_path):
    return f"f1-{cell.key}:{point_path.parent.resolve()}"


def command_for(cell, server, path):
    prompt, output = cell.shape
    return [sys.executable, "-m", "b200.loadtest", "--base", server["base"], "--model", MODEL,
            "--prompt-len", str(prompt), "--max-tokens", str(output), "--levels", str(cell.concurrency),
            "--seed", str(cell.seed), "--cache-salt", cell_cache_salt(cell, path), "--duration", str(MEASUREMENT), "--warmup", str(WARMUP),
            "--vllm-pid", str(server["pid"]), "--vllm-log", server["log"], "--out", str(path), "--stream",
            *(["--rate", str(cell.rate)] if cell.rate else [])]


def collect_cell(manifest, manager, server, cell):
    path = manifest.out / "cells" / cell.key
    path.mkdir(parents=True)
    points = path / "point.csv"
    command = command_for(cell, server, points)
    raw = Path(request_csv(str(points)))
    salt = cell_cache_salt(cell, points)
    manifest.current = cell.key
    manifest.record(cell, status="running", started_at=stamp(), command=command,
                    cache_salt=salt, point=str(points.relative_to(manifest.out)),
                    summary=str(points.with_name("point_summary.json").relative_to(manifest.out)),
                    requests=str(raw.relative_to(manifest.out)))
    try:
        before = wait_idle(manager, server)
        manifest.record(cell, drained_before=before)
        if not before:
            raise RuntimeError("pre-cell drain timed out")
        if shared_baseline():
            look_for_others(manifest)
        code = run_child(command, dict(os.environ, CUDA_VISIBLE_DEVICES=server["gpu_index"], PIP_USER="0"),
                         path / "run.log", manager, server, WARMUP + MEASUREMENT + 1250)
        manifest.record(cell, exit_code=code)
        after = wait_idle(manager, server)
        manifest.record(cell, drained_after=after)
        if code not in (0, 2):
            raise RuntimeError("loadtest failed or post-cell drain timed out")
        row = read_point(points)
        peak = numeric(row, "prefix_cache_hit_peak_pct")
        manifest.record(cell, prefix_cache_hit_peak_pct=peak)
        if has_prefix_reuse(peak):
            manifest.record(cell, status="invalid", reason=PREFIX_CACHE_REASON, finished_at=stamp())
            raise ValueError(PREFIX_CACHE_REASON)
        if not after:
            raise RuntimeError("post-cell drain timed out")
        expected = {"concurrency": str(cell.concurrency), "seed": str(cell.seed),
                    "prompt_len": str(cell.shape[0]), "max_tokens": str(cell.shape[1]), "cache_salt": salt}
        if cell.rate:
            expected.update(load_mode="open-loop", arrival_rate_req_per_s=str(cell.rate))
        if any(row.get(k) != v for k, v in expected.items()):
            raise ValueError("cell identity does not match the sealed grid")
        if (code or not eligible_point(row) or row.get("drained") != "True" or not raw.is_file()
                or (numeric(row, "ttft_samples_client") or 0) < (MIN_OPEN_LOOP_REQUESTS if cell.rate else MIN_P95_REQUESTS)
                or (numeric(row, "ttft_p95_s_client") or 0) <= 0):
            raise ValueError("invalid cell, missing raw requests, or insufficient streaming TTFT samples")
        manifest.record(cell, status="complete", finished_at=stamp())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        if manifest.data["cells"][cell.key]["status"] != "invalid":
            manifest.record(cell, status="incomplete", reason=str(exc) or "interrupted", finished_at=stamp())
        raise
    finally:
        manifest.current = None


def f3_phase(manifest, manager, server, floods):
    """F3 coalition trials on the already running server. A failure here is recorded, never fatal to the F1 data."""
    record = manifest.data["f3"] = {"status": "running", "floods": list(floods), "started_at": stamp()}
    manifest.save()
    try:
        if not wait_idle(manager, server):
            raise RuntimeError("pre-F3 drain timed out")
        out = manifest.out / "f3_coalitions"
        command = [sys.executable, "scripts/f3_coalitions.py", "--upstream", server["base"], "--model", MODEL,
                   "--floods", *map(str, floods), "--repeats", "3", "--max-tokens", "128",
                   "--prompt-words", "256", "--out", str(out)]
        record["command"] = command
        with (manifest.out / "f3_coalitions.log").open("xb") as log:
            child = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                     env=dict(os.environ, PIP_USER="0"))
            deadline = monotonic() + F3_TIMEOUT
            while child.poll() is None and monotonic() < deadline:
                manifest.tick()
                sleep(1)
            if child.poll() is None:
                child.terminate()
                raise RuntimeError("F3 phase timed out")
        record["exit_code"] = child.returncode
        record["status"] = "complete" if child.returncode == 0 and (out / "coalitions.json").is_file() else "failed"
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        record.update(status="failed", reason=str(exc))
    record["finished_at"] = stamp()
    manifest.save()


def verify_tier_a(path, max_seqs, gpu_uuid, commit):
    data = json.loads(path.read_text(encoding="utf-8"))
    settings = data["settings"]
    cells = schedule(data["kv_cache_tokens"], "A")
    expected = {cell.key for cell in cells}
    if (data["status"] != "COMPLETE" or settings["tier"] != "A"
            or settings["max_num_seqs"] != max_seqs or settings["gpu_uuid"] != gpu_uuid
            or settings["commit"] != commit or set(data["cells"]) != expected
            or any(row["status"] != "complete" for row in data["cells"].values())):
        raise ValueError("Tier B needs a complete Tier A manifest from the same reviewed server setting")
    return data["kv_cache_tokens"]


def script_phase(manifest, manager, server, name, command, timeout, result_file):
    """Run one helper script on the running server. A failure is recorded under manifest.data[name], never raised."""
    record = manifest.data[name] = {"status": "running", "started_at": stamp(), "command": command}
    manifest.save()
    try:
        if not wait_idle(manager, server):
            raise RuntimeError(f"pre-{name} drain timed out")
        with (manifest.out / f"{name}.log").open("xb") as log:
            child = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                     env=dict(os.environ, PIP_USER="0"))
            deadline = monotonic() + timeout
            while child.poll() is None and monotonic() < deadline:
                manifest.tick()
                sleep(1)
            if child.poll() is None:
                child.terminate()
                raise RuntimeError(f"{name} timed out")
        record["exit_code"] = child.returncode
        record["status"] = "complete" if child.returncode == 0 and (manifest.out / result_file).is_file() else "failed"
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        record.update(status="failed", reason=str(exc))
    record["finished_at"] = stamp()
    manifest.save()


def mech_phases(manifest, manager, server):
    """Tier D extras on the same server: prefill/decode interference, then the controlled stall (J1 group 2 and J2)."""
    common = ["--base", server["base"], "--model", MODEL, "--pid", str(server["pid"]), "--log", server["log"]]
    script_phase(manifest, manager, server, "interference", [
        sys.executable, "scripts/phase2_interference.py", *common, "--out", str(manifest.out / "interference")],
        INTERFERENCE_TIMEOUT, "interference/interference.json")
    script_phase(manifest, manager, server, "stall", [
        sys.executable, "scripts/stall_probe.py", *common, "--out", str(manifest.out / "stall")],
        STALL_TIMEOUT, "stall/stall.json")


def collect(args):
    if sys.platform != "linux":
        raise ValueError("execution requires the authorized Linux serving host; use --plan on the laptop")
    if os.environ.get("FORCE") == "1" or os.environ.get("DRY_RUN") == "1":
        raise ValueError("clean acquisition requires ordinary launch settings")
    commit, _ = git_preflight(False)
    gpu_uuid, _, _ = gpu_plane(args.gpu_index)
    previous_tokens = None
    if args.tier == "B":
        previous_tokens = verify_tier_a(args.tier_a_manifest, args.max_seqs, gpu_uuid, commit)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    settings = {"tier": args.tier, "commit": commit, "gpu_uuid": gpu_uuid, "gpu_index": args.gpu_index,
                "allocation": args.allocation, "max_num_seqs": args.max_seqs, "batch_tokens": BATCH_TOKENS,
                "model": MODEL, "warmup_s": WARMUP, "measurement_s": MEASUREMENT, "port": args.port,
                "shared_baseline_mib": shared_baseline()}
    manifest = GridManifest(out, settings)
    manager = CleanServer(manifest, args.port, BATCH_TOKENS)
    try:
        require_idle(manifest)
        server = manager.start()
        tokens = parse_kv_cache_tokens(server["log"])
        if previous_tokens is not None and tokens != previous_tokens:
            raise ValueError("Tier B startup KV capacity differs from Tier A")
        if shared_baseline() and tokens != CLEAN_KV_TOKENS:
            raise ValueError(f"vLLM has {tokens} KV tokens, not the {CLEAN_KV_TOKENS} it has on a GPU of its own")
        cells = schedule(tokens, args.tier)
        if args.fill:
            missing = choose(args.fill)[1]
            cells = [cell for cell in cells if cell.key in missing]
        manifest.plan(tokens, cells, args.max_seqs)
        for number, cell in enumerate(cells):
            if number == args.max_cells:
                raise ValueError(f"stopped after {number} cells, as asked")
            try:
                collect_cell(manifest, manager, server, cell)
            except ValueError:
                # Tier D probes conditions outside the validated region: one invalid cell must not discard the rest.
                # In tiers J and K every scorer counts a failed cell as a miss (docs/evidence/j11_prereg.md).
                if args.tier not in ("D", "J", "K"):
                    raise
        if args.mech:
            mech_phases(manifest, manager, server)
        if args.f3_floods:
            f3_phase(manifest, manager, server, args.f3_floods)
        manifest.sample()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        manifest.data["reason"] = str(exc) or "interrupted"
        manifest.save()
        raise
    finally:
        if manager.attempts:
            manager.stop(manager.attempts[-1])
    manifest.data["status"] = "COMPLETE"
    manifest.data["integrity_review"] = "pending: reconcile same-window GPU process and allocation evidence"
    manifest.save()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tier", choices=("A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K"), default="A")
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--kv-cache-tokens", type=int)
    parser.add_argument("--max-seqs", type=int)
    parser.add_argument("--gpu-index", type=int)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--allocation", help="approved clean-slot evidence identifier")
    parser.add_argument("--tier-a-manifest", type=Path)
    parser.add_argument("--fill", type=Path, nargs="+", help="measure only the cells that these runs of the same tier still miss")
    parser.add_argument("--max-cells", type=int, help="stop after this many cells; --fill goes on with the others")
    parser.add_argument("--mech", action="store_true", help="tier D: run the interference and stall helpers on the same server")
    parser.add_argument("--f3-floods", type=int, nargs="*", default=[], help="run F3 coalition trials on the same server")
    args = parser.parse_args(argv)
    if args.plan:
        try:
            cells = schedule(args.kv_cache_tokens, args.tier)
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps({"tier": args.tier, "required_max_seqs": max(c.concurrency for c in cells),
                          "planned_seconds": len(cells) * (WARMUP + MEASUREMENT),
                          "cache_salt": "one namespace per cell and run directory",
                          "prefix_cache_hit_limit_pct": PREFIX_CACHE_LIMIT_PCT,
                          "cells": [asdict(c) for c in cells]}, indent=2))
        return
    if (args.kv_cache_tokens is not None or args.out is None or not args.allocation
            or args.gpu_index is None or args.gpu_index < 0 or not args.max_seqs or args.max_seqs < 1
            or not 0 < args.port < 65536 or args.port == 8001
            or (args.tier == "B" and args.tier_a_manifest is None)):
        parser.error("provide --out, --allocation, --gpu-index, --max-seqs and a valid port; "
                     "Tier B also requires --tier-a-manifest; --kv-cache-tokens is plan-only")
    try:
        signal.signal(signal.SIGTERM, _interrupt)
        collect(args)
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))


def _interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    main()
