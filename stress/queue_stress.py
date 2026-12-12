"""Stress queue state with an owned dummy child and injected filesystem failures."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import errno
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

from b200 import night_queue as night
from stress.gateway_stress import free_port


JOBS = ("sweep", "repeats")
SETTINGS = {"dry_run": True, "commit": "synthetic"}


class FixtureQueue(night.Queue):
    def __init__(self, manifest, hold):
        manager = SimpleNamespace(manifest=manifest, acquire=lambda: {}, require_alive=lambda _: None)
        super().__init__(manifest, manager, True)
        self.hold = hold

    def attempt_step(self, job, step, server, directory):
        if job == "sweep":
            (directory / "evidence.txt").write_text("completed synthetic step", encoding="utf-8")
            return
        pid_file = self.manifest.out / "child.pid"
        script = ("import os, sys, time; from pathlib import Path; "
                  "Path(sys.argv[1]).write_text(str(os.getpid()), encoding='ascii'); time.sleep(float(sys.argv[2]))")
        code = night.run_child([sys.executable, "-c", script, str(pid_file), str(self.hold)],
                               os.environ.copy(), directory / "child.log", self.server, server, 15)
        if code:
            raise RuntimeError(f"dummy child exited {code}")

    def summarize_job(self, *_):
        pass


def worker(out, hold):
    os.environ["DRY_RUN"] = "1"

    def interrupt(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    try:
        with night.queue_lock(out):
            return FixtureQueue(night.Manifest(out, JOBS, SETTINGS), hold).run()
    except KeyboardInterrupt:
        return 143


def injected_write(out, error):
    out.mkdir()
    manifest = night.Manifest(out, JOBS, SETTINGS)
    save = night.write_state_file
    injected = False

    def fault(path, contents):
        nonlocal injected
        if not injected and path.name == "STATUS.md":
            injected = True
            raise OSError(error, "simulated filesystem failure")
        return save(path, contents)

    with patch.object(night, "write_state_file", fault):
        return FixtureQueue(manifest, 0).run()


def atomic_status(out, cycles):
    out.mkdir()
    manifest = night.Manifest(out, JOBS, SETTINGS)
    stop = Event()

    def read():
        seen = 0
        while not stop.is_set():
            text = (out / "STATUS.md").read_text(encoding="utf-8")
            if not text.startswith("# B200 Night Queue\n") or not text.rstrip().endswith("Server starts: 0/3."):
                raise AssertionError("torn STATUS.md")
            seen += 1
        return seen

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(read)
        try:
            for _ in range(cycles):
                manifest.save()
        finally:
            stop.set()
        return future.result()


def interrupt_resume(out, kill_child, rng):
    out.mkdir()
    args = [sys.executable, "-m", "stress.queue_stress", "--worker", str(out)]
    with (out / "first.log").open("wb") as log:
        proc = subprocess.Popen([*args, "--hold", "10"], stdout=log, stderr=subprocess.STDOUT)
        pid_file = out / "child.pid"
        child = None
        identity = None
        try:
            deadline = monotonic() + 8
            while proc.poll() is None and monotonic() < deadline:
                if pid_file.exists():
                    raw = pid_file.read_text(encoding="ascii")
                    if raw.isdecimal():
                        child = int(raw)
                        break
                sleep(0.03)
            if child is None:
                raise RuntimeError(f"Dummy child did not start; see {out / 'first.log'}")
            identity = night.process_start(child)
            sleep(rng.uniform(0.01, 0.12))
            if not identity or night.process_start(child) != identity:
                raise RuntimeError("Dummy child identity changed")
            if kill_child:
                os.kill(child, signal.SIGKILL)
            else:
                proc.terminate()
            first = proc.wait(timeout=8)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if child is not None and identity is not None and night.process_start(child) == identity:
                with suppress(ProcessLookupError):
                    os.kill(child, signal.SIGKILL)
    manifest = out / "queue_manifest.json"
    before = json.loads(manifest.read_text(encoding="utf-8"))
    with (out / "resume.log").open("wb") as log:
        second = subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, timeout=10).returncode
    after = json.loads(manifest.read_text(encoding="utf-8"))
    assert first == (1 if kill_child else 143) and second == 0
    assert before["jobs"]["sweep"] == after["jobs"]["sweep"]
    assert after["jobs"]["repeats"]["status"] == "completed"
    return {"first_exit": first, "resume_exit": second, "completed_step_preserved": True}


def stale_gateway(out):
    records = out / "gateway" / "fixture" / "attempt-01-fixture" / "gateway-processes"
    records.mkdir(parents=True)
    port = free_port()
    code = ("import socket, sys, time; from pathlib import Path; "
            "s=socket.socket(); s.bind(('127.0.0.1',int(sys.argv[1]))); s.listen(); "
            "Path(sys.argv[2]).touch(); time.sleep(20)")
    ready = out / "ready"
    child = subprocess.Popen([sys.executable, "-c", code, str(port), str(ready)], start_new_session=True)
    try:
        deadline = monotonic() + 5
        while not ready.is_file():
            if child.poll() is not None or monotonic() >= deadline:
                raise RuntimeError("Synthetic gateway listener did not start")
            sleep(0.02)
        identity = night.process_start(child.pid)
        if identity is None:
            raise RuntimeError("No process identity for the synthetic listener")
        (records / str(child.pid)).write_text(identity, encoding="ascii")
        night.wait_gateway_port(SimpleNamespace(out=out, tick=lambda: None), port)
        return child.wait(timeout=2) == -signal.SIGTERM
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def run_queue(out, full):
    out.mkdir(parents=True)
    result = {"scenario_errors": {}}

    def record(name, scenario):
        try:
            result[name] = scenario()
        except (OSError, AssertionError, RuntimeError, subprocess.SubprocessError) as exc:
            result["scenario_errors"][name] = f"{type(exc).__name__}: {exc}"

    record("atomic_status_reads", lambda: atomic_status(out / "atomic", 200 if full else 24))
    for code, name in ((errno.ENOSPC, "disk_full"), (errno.EACCES, "unwritable")):
        try:
            result[name] = {"exit": injected_write(out / name, code)}
        except OSError as exc:
            result[name] = {"uncaught_errno": exc.errno}
    if sys.platform.startswith("linux"):
        rng = random.Random(7)
        for i in range(8 if full else 2):
            name = f"interruption-{i}"
            record(name, lambda: interrupt_resume(out / name, i % 2 == 0, rng))
        record("stale_gateway_stopped", lambda: stale_gateway(out / "stale"))
    else:
        result["process_signals"] = "skipped: requires Linux process groups and /proc"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--hold", type=float, default=0)
    args = parser.parse_args()
    raise SystemExit(worker(args.worker, args.hold))


if __name__ == "__main__":
    main()
