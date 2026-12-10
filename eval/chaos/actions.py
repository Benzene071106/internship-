"""Bounded, local fault actions. The CLI is dry-run unless explicitly armed."""
import asyncio
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
from tempfile import TemporaryDirectory
from time import sleep, time


MAX_SCRATCH_BYTES = 2_000_000_000
MIN_FREE_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    uid: int
    started: str
    boot_id: str


def process_identity(pid: int) -> ProcessIdentity:
    if pid <= 1:
        raise ValueError("a vLLM PID greater than one is required")
    proc = Path("/proc") / str(pid)
    if proc.stat().st_uid != os.geteuid():
        raise ValueError("vLLM process must belong to the current user")
    parts = proc.joinpath("stat").read_text(encoding="utf-8").rsplit(")", 1)[-1].split()
    if len(parts) <= 19 or parts[0] == "Z":
        raise ValueError("recorded process is unavailable")
    args = proc.joinpath("cmdline").read_bytes().split(b"\0")
    if not any(Path(os.fsdecode(a)).name == "vllm" and b == b"serve" for a, b in zip(args, args[1:])):
        raise ValueError("PID is not a vLLM serve process")
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    return ProcessIdentity(pid, os.geteuid(), parts[19], boot_id)


def stop_server(record: ProcessIdentity, *, acknowledge, clock=time):
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        raise ValueError("server stop requires Linux pidfd support")
    if type(record.pid) is not int or record.pid <= 1:
        raise ValueError("invalid recorded PID")
    descriptor = os.pidfd_open(record.pid)
    try:
        if process_identity(record.pid) != record:
            raise ValueError("recorded process identity no longer matches")
        start = clock()
        signal.pidfd_send_signal(descriptor, signal.SIGTERM)
    finally:
        os.close(descriptor)
    acknowledge()
    return start, clock()


def local_scratch(path: Path) -> Path:
    path = path.resolve(strict=True)
    tmp = Path("/tmp").resolve(strict=True)
    if not path.is_dir() or tmp not in path.parents or Path.home().resolve() in (path, *path.parents):
        raise ValueError("scratch must be a dedicated directory under /tmp outside the home directory")
    matches = []
    mountinfo = Path("/proc/self/mountinfo").read_text(encoding="utf-8")
    for line in mountinfo.splitlines():
        left, right = line.split(" - ", 1)
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), left.split()[4])
        root = Path(mount)
        if root == path or root in path.parents:
            matches.append((len(root.parts), right.split()[0]))
    if not matches or max(matches)[1] not in {"tmpfs", "overlay", "ext4", "xfs", "btrfs"}:
        raise ValueError("scratch must be on a supported local filesystem")
    return path


def fill_scratch(path: Path, size: int, seconds: float, *, clock=time, wait=sleep):
    if not 0 < size <= MAX_SCRATCH_BYTES or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("invalid scratch size or hold time")
    path = local_scratch(path)
    if shutil.disk_usage(path).free < size + MIN_FREE_BYTES:
        raise ValueError("insufficient free scratch space")
    if not hasattr(os, "posix_fallocate"):
        raise ValueError("disk fault requires Linux allocation support")
    with TemporaryDirectory(prefix="stage9-", dir=path) as directory:
        with (Path(directory) / "allocation.bin").open("xb") as file:
            os.posix_fallocate(file.fileno(), 0, size)
            start = clock()
            wait(seconds)
    return start, clock()


def replay_burst(data: Path, start_s: int, end_s: int, compression: float, multiplier: float,
                 group: str, out: Path):
    import yaml

    from replay.__main__ import CONFIG
    from replay.driver import run_replay
    from replay.plan import select

    effective = compression * multiplier
    if not math.isfinite(effective) or compression <= 0 or multiplier <= 1:
        raise ValueError("a positive compression and burst multiplier greater than one are required")
    if out.exists():
        raise ValueError("use a new burst output directory")
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    arrivals, duration = select(data, config, "fit", start_s, end_s, effective)
    selected = [arrival for arrival in arrivals if arrival.row.group == group]
    if not selected:
        raise ValueError("the selected fit window has no requests for this group")
    summary = asyncio.run(run_replay(selected, duration, "http://127.0.0.1:8001", out, part="fit",
                                     trace_window={"start_s": start_s, "end_s": end_s,
                                                   "compression": effective, "rate_multiplier": multiplier}))
    if not summary["valid"]:
        raise ValueError("burst replay was invalid; see its summary")
    with (out / "events.jsonl").open(encoding="utf-8") as file:
        start = json.loads(next(file))["ts"]
    return start, start + duration
