import asyncio
from argparse import Namespace
import os
from pathlib import Path
import subprocess
import sys

import pytest

from stress import fair_queue_gpu
from stress.fair_queue_gpu import BURSTS, SETTINGS, judge

PLAN = (Path(__file__).parents[1] / "docs/fair_queue_gpu.md").read_text(encoding="utf-8")


def trials(**changes):
    """Three repeats in which the queue helps, with one number changed for one (burst, setting)."""
    rows = [{"burst": burst, "setting": setting, "repeat": repeat, "requests": 40, "ok": 40, "all_done_s": 10,
             "quiet_ttft_p95_s": 0.1 if burst == "none" else 5 if setting == "off" else 1}
            for burst in BURSTS for setting in SETTINGS for repeat in range(3)]
    for row in rows:
        row.update(changes.get(f"{row['burst']}/{row['setting']}", {}))
    return rows


@pytest.mark.parametrize("changes, verdict", [
    ({}, "PASS"),
    ({"many chats/on": {"quiet_ttft_p95_s": 2.6}}, "FAIL"),       # The quiet team still waits.
    ({"long prompts/on": {"all_done_s": 20.1}}, "FAIL"),          # The server does half the work.
    ({"none/on": {"quiet_ttft_p95_s": 0.16}}, "FAIL"),            # It costs time when nobody bursts.
    ({"long answers/on": {"ok": 39}}, "FAIL"),
    ({"long answers/off": {"ok": 39}}, "INVALID"),
    ({"many chats/off": {"quiet_ttft_p95_s": 0.2}, "many chats/on": {"quiet_ttft_p95_s": 0.2}}, "INVALID"),  # Nothing to protect.
    ({"many chats/24576": {"quiet_ttft_p95_s": 99, "ok": 0}}, "PASS"),  # Only reported.
])
def test_verdict(changes, verdict):
    assert judge(trials(**changes))["verdict"] == verdict


def test_the_runner_can_repeat_it_with_resume():
    args = ["--base", "http://127.0.0.1:1", "--model", "m", "--pid", "1", "--vllm-log", "log", "--out", "out"]
    assert vars(fair_queue_gpu.options("").parse_args([*args, "--resume"])) == {**vars(fair_queue_gpu.options("").parse_args(args)), "resume": True}


def test_plan_states_the_marks_and_the_bursts_that_are_used():
    for mark in (fair_queue_gpu.IDLE_COST_S, fair_queue_gpu.PROTECTED, fair_queue_gpu.PRICE):
        assert f"| {mark} |" in PLAN
    assert f"{fair_queue_gpu.REPEATS} times" in PLAN and f"at least {fair_queue_gpu.HURTS:.0f} times" in PLAN
    for name, shape in list(BURSTS.items())[1:]:
        assert f"| {name} | " + " | ".join(map(str, shape)) + " |" in PLAN


@pytest.mark.skipif(sys.platform != "linux", reason="uses process groups, as on the GPU host")
@pytest.mark.parametrize("gone", [False, True])
def test_result_exists_only_if_vllm_lived_to_the_end(tmp_path, monkeypatch, gone):
    monkeypatch.setattr(fair_queue_gpu, "BURSTS", {"none": BURSTS["none"]})
    monkeypatch.setattr(fair_queue_gpu, "judge", lambda rows: {"verdict": "PASS", "checks": [], "ok": sum(row["ok"] for row in rows)})
    dead = subprocess.Popen(["true"])
    dead.wait()
    args = Namespace(out=tmp_path, rehearse=True, repeats=1, scale=0.1, model="m", pid=dead.pid if gone else os.getpid(), vllm_log=None)
    assert asyncio.run(fair_queue_gpu.main(args)) == (2 if gone else 0)
    assert (tmp_path / "result.json").exists() != gone
