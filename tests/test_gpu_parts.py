"""A stopped GPU test goes on with what is missing."""
import asyncio
from functools import partial
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from forecast import trouble
from scripts import gpu_parts, late_probe
from scripts.drills import port
from stress.scorecard_gpu import descendants

ROOT = Path(__file__).resolve().parents[1]
linux = pytest.mark.skipif(sys.platform != "linux", reason="puts a fake nvidia-smi on the PATH and stops processes the Linux way")


def write(out, name, text="measured\n"):
    with gpu_parts.part(out, name) as folder:
        (folder / "rows").write_text(text)


def test_a_part_counts_only_when_it_is_finished(tmp_path):
    with pytest.raises(KeyboardInterrupt), gpu_parts.part(tmp_path, "a") as folder:
        (folder / "rows").write_text("half a li")
        (folder / "more").write_text("")
        raise KeyboardInterrupt
    assert gpu_parts.missing(tmp_path, ["a", "b"]) == ["a", "b"]
    write(tmp_path, "a")
    assert gpu_parts.missing(tmp_path, ["a", "b"]) == ["b"]
    assert sorted(file.name for file in (tmp_path / "a").iterdir()) == ["rows", "times.json"]


def test_what_a_visitor_may_have_disturbed_is_measured_again_and_kept_apart(tmp_path, monkeypatch):
    for name, start in (("early", 1000), ("last", 2000), ("later", 3000)):
        clock = iter((start, start + 300))
        monkeypatch.setattr(gpu_parts.time, "time", lambda: next(clock))
        write(tmp_path, name)
    (tmp_path / "disturbed").write_text("2330\n")  # the runner's note, 30 seconds after the end of `last`
    assert gpu_parts.missing(tmp_path, ["early", "last", "later"]) == ["last"]
    clock = iter((4000, 4300))
    write(tmp_path, "last", "again\n")
    assert gpu_parts.missing(tmp_path, ["early", "last", "later"]) == []
    assert sorted(file.read_text() for file in tmp_path.glob("last*/rows")) == ["again\n", "measured\n"]


@linux
@pytest.mark.parametrize(("answers", "busy"), [("0", False), ("71 0", False), ("71 64 88", True), ("error error error", True)])
def test_work_of_others_between_two_parts_pauses_the_test(tmp_path, monkeypatch, answers, busy):
    (tmp_path / "answers").write_text("\n".join(answers.split()) + "\n")
    smi = tmp_path / "nvidia-smi"
    smi.write_text(f"#!/bin/bash\nhead -1 {tmp_path}/answers; sed -i 1d {tmp_path}/answers\n")
    smi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(gpu_parts, "LOOK_S", 0)
    if busy:
        with pytest.raises(SystemExit, match="PAUSED"):  # the word the runner looks for
            asyncio.run(gpu_parts.require_idle_gpu())
    else:
        asyncio.run(gpu_parts.require_idle_gpu())


@pytest.fixture
def server(tmp_path, monkeypatch):
    """What scripts/holiday.sh gives to a test: a server that goes on when the test is stopped. And a GPU that nobody uses."""
    smi = tmp_path / "bin/nvidia-smi"
    smi.parent.mkdir()
    smi.write_text("#!/bin/sh\necho 0\n")
    smi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{smi.parent}:{os.environ['PATH']}")
    vllm = subprocess.Popen([sys.executable, "-m", "stress.fake_vllm"], cwd=ROOT, env={**os.environ, "OUT": str(tmp_path / "server"), "PORT": str(port())})
    ready = tmp_path / "server/queue-server.ready"
    while not (ready.is_file() and ready.stat().st_size):
        assert vllm.poll() is None
        time.sleep(0.1)
    base, _, pid, _, _, log, *_ = ready.read_text().splitlines()
    yield ["--base", base, "--model", "stand-in", "--pid", pid, "--vllm-log", log, "--out", str(tmp_path / "out")]
    vllm.terminate()
    vllm.wait()


def states(pid):
    return [Path(f"/proc/{one}/stat").read_text().rpartition(")")[2].split()[0] for one in [pid, *descendants(pid)]]


def stopped_and_started_again(code, arguments, finished, stop):
    """SIGTERM to the process group of the test, as the runner does it, once `finished` lines are printed and `stop()` returns."""
    command = [sys.executable, "-c", code, *arguments]
    child = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, start_new_session=True)
    before = [child.stdout.readline() for _ in range(finished)]
    stop()
    os.killpg(child.pid, signal.SIGTERM)
    assert child.wait(30)
    with pytest.raises(ProcessLookupError):  # nothing of ours is left behind
        os.killpg(child.pid, 0)
    out = Path(arguments[-1])
    assert not (out / "result.json").exists()  # so nothing can be scored
    done = {file: file.read_bytes() for times in out.glob("*/times.json") for file in times.parent.iterdir()}
    refused = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert refused.returncode == 2 and "--resume" in refused.stderr
    again = subprocess.run([*command, "--resume"], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert again.returncode == 0 and (out / "result.json").exists(), again.stderr
    assert done and all(file.read_bytes() == content for file, content in done.items())
    return before, again.stdout.splitlines(keepends=True), out


@linux
def test_trouble_is_stopped_during_a_stall_started_again_and_scored(tmp_path, server, monkeypatch):
    short = {"SECONDS": 40.0, "STALL_AT": 10.0, "STALL_S": 20.0, "EPISODES": [("calm", None, 0.0), ("stall", None, 0.0)]}
    code = f"""import functools, sys
from forecast import trouble
from scripts import gpu_parts
gpu_parts.LOOK_S = 0
vars(trouble).update({short!r}, order=lambda: [0, 1], measure=functools.partial(trouble.measure, scale=0.1))
sys.exit(trouble.main(sys.argv[1:]))"""
    pid = int(server[server.index("--pid") + 1])

    def paused():
        while "T" not in states(pid):
            time.sleep(0.05)
    before, after, out = stopped_and_started_again(code, server, 1, paused)
    assert (before, after) == (["episode 0: calm done\n"], ["episode 1: stall done\n"]) and "T" not in states(pid)
    for name, value in short.items():
        monkeypatch.setattr(trouble, name, value)
    result = trouble.score_folder(out)
    assert [row["kind"] for row in result["episodes"]] == ["calm", "stall"] and result["calm"] == "PASS"
    assert trouble.load(out)[1].ttft.max() > 15  # it really stood still


@linux
def test_late_probe_is_stopped_between_the_arms_of_a_burst_started_again_and_scored(server, monkeypatch):
    """The Gateways append to their logs. One row too many in the scored logs and nothing would be scored."""
    short = {"SECONDS": 1, "BURST_AT": 0.2, "KINDS": {"many chats": (30, 0.5, 300, 300, 32), "small burst": (20, 0.5, 300, 300, 32)}}
    code = f"""import functools, sys
from scripts import gpu_parts, late_probe
gpu_parts.LOOK_S = 0
vars(late_probe).update({short!r}, schedule=functools.partial(late_probe.schedule, ("many chats", "small burst"), (1,)))
sys.exit(late_probe.main(sys.argv[1:]))"""
    before, after, out = stopped_and_started_again(code, server, 3, partial(time.sleep, 1))
    assert [[line.split(":")[0] for line in lines] for lines in (before, after)] == [["1 of 4", "2 of 4", "3 of 4"], ["3 of 4", "4 of 4"]]
    for name, value in short.items():
        monkeypatch.setattr(late_probe, name, value)
    result = late_probe.read(out)
    assert result["failed"] == 0 and result["count_not_given_back"] == []
    assert result["requests"] == 2 * sum(len(late_probe.trial(kind, 1)) for kind in short["KINDS"])
