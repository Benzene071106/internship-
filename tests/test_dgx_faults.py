"""Faults that a review found before the DGX nights: what the night, the probes and the scorers must not do."""
import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import aiohttp
import pytest

from tests.test_night import night  # noqa: F401
from tests.test_run_probe import dgx, run  # noqa: F401

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="DGX launchers use Linux tools")
ROOT = Path(__file__).resolve().parents[1]


def test_night_waits_for_the_complete_j7_not_a_stopped_one(night, tmp_path):
    """J7 was started twice; one run stopped, one is COMPLETE. J8 must be told to wait for the COMPLETE one.
    `compgen -G` lists in directory order, which is arbitrary. The COMPLETE run is the one it happens to list last."""
    shutil.rmtree(tmp_path / "sweeps/j7-a")
    for name in ("j7-3f2a901", "j7-b77c0de"):
        (tmp_path / "sweeps" / name).mkdir()
    listed = subprocess.run(["bash", "-c", f'compgen -G "{tmp_path}/sweeps/j7-*"'], capture_output=True, text=True).stdout.split()
    for path, status in zip(listed, ("INCOMPLETE", "COMPLETE")):
        Path(path, "f1_grid_manifest.json").write_text(json.dumps({"status": status}))
    (tmp_path / "clone/scripts/queue_open_loop.sh").write_text('echo "$1" >> "$HOME/after"\n')
    night()
    assert (tmp_path / "after").read_text().splitlines()[0] == listed[1]


J3 = """
import sys, time
from pathlib import Path
sys.path.insert(0, {root!r})
from b200 import f1_clean_sweep as sweep
from forecast import j3
home = Path({home!r})
sweep.ROOT = home / "clone"
sweep.git_preflight = lambda _: ("abc", [])
sweep.gpu_plane = lambda _: ("GPU-1", 0, 0)
sweep.require_idle = lambda _: None
sweep.CleanServer.wait_ready = lambda self, attempt: {{"base": "http://127.0.0.1:1"}}
def phase(*_):
    (home / "replaying").write_text("x")
    time.sleep(60)
sweep.script_phase = phase
j3.main(["collect", "--gpu-index", "0", "--allocation", "x", "--out", str(home / "out")])
"""


def test_stopping_the_night_also_stops_the_vllm_of_j3(tmp_path):
    """dgx_day.md: `kill -TERM -- -PID` also stops our vLLM. The server has its own session, so J3 itself must stop it."""
    (tmp_path / "clone/b200").mkdir(parents=True)
    (tmp_path / "clone/b200/full_sweep.sh").write_text("exec sleep 45\n")
    job = subprocess.Popen([sys.executable, "-c", J3.format(root=str(ROOT), home=str(tmp_path))], start_new_session=True)
    deadline = time.monotonic() + 30
    while not (tmp_path / "replaying").exists():
        assert time.monotonic() < deadline and job.poll() is None
        time.sleep(0.05)
    pid = json.loads((tmp_path / "out/f1_grid_manifest.json").read_text())["server_attempts"][0]["wrapper_pid"]
    os.killpg(job.pid, signal.SIGTERM)
    job.wait(30)
    try:
        assert not Path(f"/proc/{pid}").exists() or "Z" in Path(f"/proc/{pid}/stat").read_text().split(") ")[1][:1]
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_an_invalid_probe_leaves_no_verdict_behind(dgx):
    """Another process arrives on the GPU during the prefix sweep. The run is INVALID, so no file may say PASS."""
    (dgx / "bin/nvidia-smi").write_text('#!/bin/bash\nif [[ $* == *compute-apps* ]]; then echo "$RANDOM$RANDOM, 9"; else cat "$HOME/gpu"; fi\n')
    (dgx / "clone/scripts/prefix_sweep.py").write_text(
        "import sys\nfrom pathlib import Path\na = dict(zip(sys.argv[1::2], sys.argv[2::2]))\nPath(a['--out'], 'result.json').write_text('{\"verdict\": \"PASS\"}')\n")
    result = run(dgx, "run_probe.sh", "prefix")
    assert "INVALID" in result.stderr
    assert [path.name for path in (dgx / "sweeps/prefix-abc1234").glob("*result.json")] == ["invalid-result.json"]


def test_a_run_shared_with_another_process_is_not_scored(tmp_path):
    """open_loop_prereg.md: INVALID if another process used the GPU during the run. gpu_samples.jsonl shows one; J8 is scored anyway."""
    import csv
    from b200 import f1_clean_sweep as job
    from scripts import open_loop_score as scorer
    cells = {}
    for cell in job.schedule(443_536, "G"):
        point = tmp_path / "cells" / cell.key / "point.csv"
        point.parent.mkdir(parents=True)
        with point.open("w", newline="") as file:
            csv.writer(file).writerows([["kv_capacity_seqs", "ttft_p95_s_client"], [cell.capacity, 2.0]])
        cells[cell.key] = {"status": "complete", "point": str(point.relative_to(tmp_path))}
    (tmp_path / "f1_grid_manifest.json").write_text(json.dumps(
        {"status": "COMPLETE", "settings": {"tier": "G"}, "kv_cache_tokens": 443_536, "cells": cells}))
    ours, shared = ["GPU-1, 100, 150000"], ["GPU-1, 100, 150000", "GPU-1, 777, 16000"]

    def samples(*lists):
        rows = [{"ts": "t", "cell": cell, "compute_apps": apps} for cell, apps in ((None, []), *(("c", apps) for apps in lists))]
        (tmp_path / "gpu_samples.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    samples(ours, [], ["GPU-1, 100, 160000"])  # one failed reading and more memory of our own are fine
    assert len(scorer.load(tmp_path)) == 20
    for wrong in ((ours, shared, ours), (shared, ours), ([], [])):
        samples(*wrong)
        with pytest.raises(ValueError, match="nothing is scored"):
            scorer.load(tmp_path)


def test_a_chat_cannot_hide_its_size_behind_a_short_prompt_field(tmp_path):
    """Same as test_long_prompts_at_the_same_time, but the chat also carries an unused `prompt`."""
    from gateway.app import create_app, load_config
    from stress.mock_vllm import Knobs, app, serve

    async def exercise():
        async with serve(app(Knobs(latency=0.3))) as backend:
            config = replace(load_config("configs/gateway.yaml"), upstream_url=backend,
                             log_path=tmp_path / "requests.jsonl", daily_token_budget={"a": 1000})
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as session:
                async def send(extra):
                    body = {"messages": [{"role": "user", "content": "word" * 600}], "max_tokens": 1, **extra}
                    async with session.post(gateway + "/v1/chat/completions", headers={"X-Group": "a"}, json=body) as response:
                        return response.status
                return sorted(await asyncio.gather(*(send({"prompt": "x"}) for _ in range(5))))
    assert asyncio.run(exercise()) == [200, 200, 429, 429, 429]


def test_fair_queue_survives_random_use():
    """Random arrivals, first tokens and hang-ups must drain, respect the limit and leave nothing."""
    import random
    from gateway.fair_queue import FairQueue
    for seed in range(300):
        rng, queue, sent, waiting = random.Random(seed), FairQueue(50, {"a": 3}), [], []
        for step in range(300):
            act = rng.random()
            if act < 0.5 and step < 250:
                item = (rng.choice("abcd"), rng.randint(1, 80), object())
                queue.add(item[0], item[1], rng.randint(1, 99), item)
                waiting.append(item)
            elif act < 0.65 and waiting:
                item = waiting.pop(rng.randrange(len(waiting)))
                queue.discard(item[0], item)
            elif sent:
                queue.done(sent.pop(rng.randrange(len(sent)))[1])
            for item in queue.ready():
                waiting.remove(item)
                sent.append(item)
            assert queue.pending == sum(i[1] for i in sent) and (queue.pending <= 50 or len(sent) == 1)
            assert sent or not waiting
        while sent:
            queue.done(sent.pop()[1])
            for item in queue.ready():
                waiting.remove(item)
                sent.append(item)
        assert not waiting and not queue.lines and not queue.last and queue.pending == 0


def test_night_without_its_tags_does_not_wait_on_an_idle_gpu(night, tmp_path):
    git = tmp_path / "bin/git"
    git.write_text('#!/bin/bash\ncase "$*" in *heads/main) echo "new x" ;; ls-remote*) echo "old x" ;; *) echo abc1234 ;; esac\n')
    (tmp_path / "sweeps/j8-a").mkdir()
    (tmp_path / "sweeps/j8-a/f1_grid_manifest.json").write_text('{"status": "COMPLETE"}')
    ran, summary = night()
    assert ran == ["j6", "j3", "prefix"] and summary.count("no tag on the newest main") == 2
