import asyncio
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

import numpy as np
import pytest

from forecast import trouble

ROOT = Path(__file__).resolve().parents[1]
linux = pytest.mark.skipif(sys.platform != "linux", reason="pauses processes the Linux way")


def rows(number_changes=()):
    out = [trouble.judge(trouble.EPISODES[n][0], trouble.predict(n)) for n in range(len(trouble.EPISODES))]
    for number, change in number_changes:
        out[number] = {**out[number], **change}
    return out


def test_document_quotes_the_predictions(capsys):
    trouble.main(["--plan"])
    assert capsys.readouterr().out in (ROOT / "docs/evidence/f4_trouble_prereg.md").read_text(encoding="utf-8")


def test_each_answer_has_its_own_pass_mark():
    assert trouble.score(rows())["slow rise"] == "PASS"
    late = [(0, {"lead_s": 20.0}), (1, {"lead_s": None})]
    assert trouble.score(rows(late))["slow rise"] == "FAIL"
    assert trouble.score(rows([(n, {"breach_s": None}) for n in range(3)]))["slow rise"] == "NO VERDICT"
    assert trouble.score(rows([(6, {"false": 3}), (7, {"false": 3})]))["slow rise"] == "FAIL"  # no better than never warning
    assert trouble.score(rows([(8, {"false": 1})]))["calm"] == "FAIL"
    assert trouble.score(rows([(n, {"false": 0}) for n in (10, 11, 12)]))["stall"] == "PASS"
    assert trouble.score(rows([(n, {"v4": {"late": 9, "flagged": 100, "right": 90}}) for n in (10, 11, 12)]))["burst flag in a stall"] == "FAIL"


def test_requests_fit_the_server_and_are_the_same_every_time():
    for number in range(len(trouble.EPISODES)):
        assert trouble.requests(number) == trouble.requests(number)
        assert all(0 <= at < trouble.SECONDS and prompt + output <= 4096 for at, prompt, output in trouble.requests(number))


def write_run(out, numbers, error=None):
    """A measurement as the test would write it, from the simulated server. Returns the folder of the last episode."""
    for number in numbers:
        world, folder = trouble.predict(number), out / trouble.FOLDER.format(number)
        folder.mkdir(parents=True)
        (folder / "requests.jsonl").write_text("".join(
            json.dumps({"episode": number, "sent_s": at, "ttft_s": ttft, "prompt": int(prompt), "error": error}) + "\n"
            for at, ttft, prompt in zip(world.arrival, world.ttft, world.prompt)))
        (folder / "scrapes.jsonl").write_text("".join(
            json.dumps({"episode": number, "t": t, "kv": kv, "running": 0, "waiting": 0}) + "\n" for t, kv in zip(world.series.t, world.series.kv)))
    return folder


def test_scoring_a_folder(tmp_path):
    write_run(tmp_path, trouble.order())
    with pytest.raises(ValueError, match="not complete"):
        trouble.score_folder(tmp_path)
    (tmp_path / "result.json").write_text('{"source": "vLLM"}')
    expected = trouble.score(rows())
    got = trouble.score_folder(tmp_path)
    assert {k: v for k, v in got.items() if k != "episodes"} == {k: v for k, v in expected.items() if k != "episodes"}
    (tmp_path / "result.json").write_text('{"source": "REHEARSAL, not a GPU"}')
    with pytest.raises(ValueError, match="rehearsal"):
        trouble.score_folder(tmp_path)


def test_runs_that_prove_nothing_are_refused(tmp_path):
    write_run(tmp_path / "failed", [8], error="ClientError")
    with pytest.raises(ValueError, match="INVALID.*failed"):
        trouble.load(tmp_path / "failed")
    file = write_run(tmp_path / "missing", [8]) / "requests.jsonl"
    file.write_text("\n".join(file.read_text().splitlines()[1:]) + "\n")
    with pytest.raises(ValueError, match="missing"):
        trouble.load(tmp_path / "missing")
    file = write_run(tmp_path / "no stall", [10]) / "requests.jsonl"
    file.write_text("".join(json.dumps({**json.loads(line), "ttft_s": 0.1}) + "\n" for line in file.read_text().splitlines()))
    with pytest.raises(ValueError, match="went on during the stall"):
        trouble.load(tmp_path / "no stall")


def state(pid):
    return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]


@linux
def test_the_server_is_resumed_also_when_this_process_is_killed():
    server = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        with trouble.paused(server.pid, 1):
            time.sleep(0.2)
            assert state(server.pid) == "T"
        assert state(server.pid) != "T"
        code = f"import time; from forecast import trouble\nwith trouble.paused({server.pid}, -29):\n print('on', flush=True); time.sleep(60)"
        child = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdout=subprocess.PIPE)
        child.stdout.readline()
        child.send_signal(signal.SIGKILL)
        child.wait()
        for _ in range(50):
            if state(server.pid) != "T":
                break
            time.sleep(0.1)
        assert state(server.pid) != "T"
    finally:
        server.kill()
        server.wait()


@linux
def test_a_measurement_with_a_stall_on_the_stand_in(tmp_path, monkeypatch):
    """One short stall episode against stress/fake_vllm.py: every request is written down and none got a token meanwhile."""
    for name, value in {"SECONDS": 40.0, "STALL_AT": 10.0, "STALL_S": 20.0, "EPISODES": [("stall", None, 0.0)], "REHEARSED": (0,)}.items():
        monkeypatch.setattr(trouble, name, value)
    asyncio.run(trouble.rehearse(tmp_path))
    world = trouble.load(tmp_path)[0]
    assert np.isfinite(world.ttft).all() and world.ttft.max() > 15
