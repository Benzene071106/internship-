"""The books and the marks of the long soak, and that it leaves its numbers behind when it is stopped."""
import json
import os
import random
import signal
import subprocess
import sys
from time import monotonic, sleep

import pytest

from stress.long_soak import FAILED, LOST_S, Books, growth, judge
from stress.gateway_stress import ROOT


def samples(hours, per_hour, warm=5.0):
    """Memory that rises while the Gateway warms up, moves in steps of 0.5 MiB, and may leak."""
    noise = random.Random(1)
    return [{"at_s": t, "fds": 80 + noise.randrange(20), "rss_mib": 55 + warm * min(1, t / 3000) + per_hour * t / 3600 + 0.5 * noise.randrange(2)}
            for t in range(0, int(hours * 3600) + 1, 15)]


@pytest.mark.parametrize("hours", [4, 10])
def test_a_leak_is_told_apart_from_warming_up(hours):
    assert growth(samples(hours, 0), "rss_mib", 3600)[0] < 0.5
    # 4 MiB in 40 minutes: what the soak on mocks showed, and could not explain.
    assert growth(samples(hours, 6), "rss_mib", 3600)[0] == pytest.approx(6, abs=0.5)
    assert growth(samples(hours, 1.6), "rss_mib", 3600)[0] > 1


def test_a_short_run_does_not_judge_memory():
    assert growth(samples(3.9, 6), "rss_mib", 3600) is None and growth([], "fds", 3600) is None


def report(minutes=600, memory=0.1, rows=None, **outcomes):
    return {"minutes": minutes, "outcomes": {"ok": 100_000, "refused": 50, "hung_up": 50, **outcomes}, "left_over": None,
            "rows": {"lost": 0, "differs": 0, "twice or unknown": 0, "missing numbers": 0, **(rows or {})}, "memory_mib_per_hour": memory, "files_rise": 1}


def test_the_verdict_takes_all_attempts_together():
    assert judge([report()])["verdict"] == "PASS"
    assert judge([report(memory=1.2)])["verdict"] == "FAIL"
    assert judge([report(rows={"lost": 1})])["verdict"] == "FAIL"
    assert judge([report(cut_off=int(100_000 * FAILED))])["verdict"] == "PASS"
    assert judge([report(cut_off=int(100_000 * FAILED) + 2)])["verdict"] == "FAIL"
    short = {**report(60, None), "files_rise": None}
    assert judge([short])["verdict"] == "NOT COMPLETE" == judge([])["verdict"]
    assert judge([short, report()])["verdict"] == "PASS"
    assert judge([{**short, "rows": {"lost": 1}}, report()])["verdict"] == "FAIL"  # A short attempt can still show a fault.


def test_the_books_find_every_kind_of_wrong_row(tmp_path):
    def row(seq, trace, **changes):
        return json.dumps({"seq": seq, "trace_id": trace, "group": "chat", "status": "ok", "http_code": 200, "prompt_tokens": 286, "output_tokens": 128, **changes}) + "\n"
    path = tmp_path / "gateway.jsonl"
    books = Books(path, True)
    books.seen = {name: ("chat", outcome, 0.0) for name, outcome in
                  (("good", "ok"), ("lost", "ok"), ("tokens", "ok"), ("hung", "hung_up"), ("never", "no answer"), ("late", "ok"))}
    books.asking = {"running": "chat"}
    path.write_text(row(1, "good") + row(2, "tokens", output_tokens=127) + row(4, "hung", status="error", output_tokens=None) + row(5, "running")
                    + row(6, "stranger") + row(7, "good") + row(8, "late")[:20])
    books.compare(LOST_S - 1)
    assert books.outcomes == {"ok": 2, "hung_up": 1} and books.wrong == {"lost": 0, "differs": 1, "twice or unknown": 2, "missing numbers": 1}
    with path.open("a") as stream:
        stream.write(row(8, "late")[20:])
    books.compare(LOST_S + 1)
    assert books.wrong["lost"] == 1 and books.outcomes == {"ok": 4, "hung_up": 1, "no answer": 1}  # "never" is a failed request, not a lost row.


def test_a_stop_does_not_count_what_it_broke(tmp_path):
    books = Books(tmp_path / "gateway.jsonl", True)
    books.path.write_text("")
    books.seen = {"before": ("chat", "ok", 90.0), "after": ("chat", "cut_off", 99.0)}
    books.close(100.0, 95.0)
    assert books.outcomes == {"ok": 1} and books.wrong["lost"] == 1


@pytest.mark.skipif(sys.platform == "win32", reason="process groups and /proc")
@pytest.mark.parametrize("hour,judged", [("60", False), ("1", True)])
def test_a_stop_leaves_the_numbers_behind(tmp_path, hour, judged):
    """The runner sends SIGTERM to the whole group, so the Gateway stops at the same moment."""
    with (tmp_path / "log").open("wb") as log:
        child = subprocess.Popen([sys.executable, "-m", "stress.long_soak", "--rehearse", "--minutes", "5", "--hour", hour, "--resume", "--out", str(tmp_path / "out")],
                                 cwd=ROOT, stdout=log, stderr=log, start_new_session=True)
    try:
        until = monotonic() + 60
        while not (found := list(tmp_path.glob("out/attempt-*/samples.jsonl"))) or len(found[0].read_text().splitlines()) < 7:
            assert monotonic() < until and child.poll() is None, (tmp_path / "log").read_text()
            sleep(0.2)
        os.killpg(child.pid, signal.SIGTERM)
        child.wait(10)
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
    found = json.loads((found[0].parent / "report.json").read_text())
    assert found["ended"] == "stopped" and found["outcomes"].keys() <= {"ok", "hung_up", "refused"} and not any(found["rows"].values()), found
    assert (tmp_path / "out/result.json").exists() == judged
    assert child.returncode == 2 or judged
    with pytest.raises(ProcessLookupError):
        os.killpg(child.pid, 0)  # Nothing of ours is left.
