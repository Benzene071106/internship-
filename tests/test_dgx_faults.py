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

from scripts.gpu_alone import look, memory_file_moved, require_alone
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


SERVER = {"model": "m", "max_num_seqs": 2048, "batch_tokens": 8192}


def sweep(folder, memory, apps=lambda index: [], before=936, **settings):
    """A sweep folder: two samples while the server starts, then one for every number in `memory`."""
    folder.mkdir()
    (folder / "f1_grid_manifest.json").write_text(json.dumps({"status": "COMPLETE", "settings": {**SERVER, **settings}}))
    rows = [{"cell": None, "memory_mib": before, "compute_apps": []}] * 2
    rows += [{"cell": "c", "memory_mib": mib, "compute_apps": apps(index)} for index, mib in enumerate(memory)]
    (folder / "gpu_samples.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    return folder


def test_a_clean_run_is_confirmed_with_and_without_process_ids(tmp_path):
    sweep(tmp_path / "j5-a", [157_000] * 9)
    require_alone(sweep(tmp_path / "j7-hidden", [157_100, 157_150, 157_120]))
    require_alone(sweep(tmp_path / "j7-shared", [171_400] * 3, before=15_324))
    require_alone(sweep(tmp_path / "j7-listed", [157_100, 157_150], lambda index: ["GPU-1, 100, 156000"] if index else []))


def test_a_sweep_in_which_someone_else_computed_is_not_scored(tmp_path):
    sweep(tmp_path / "j5-a", [157_000] * 3)
    run = sweep(tmp_path / "j8-a", [157_000] * 3)
    path = run / "f1_grid_manifest.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "others_computed": [{"ts": "10:00", "cell": "c", "util_pct": 60}]}))
    with pytest.raises(ValueError, match="INVALID, someone else computed"):
        require_alone(run)


@pytest.mark.parametrize(("memory", "apps", "message"), [
    ([157_000, 157_000, 158_000, 157_000], lambda index: [], "NOT CONFIRMED, GPU memory moved"),
    ([172_300, 157_000], lambda index: [], "NOT CONFIRMED, GPU memory moved"),
    ([172_300] * 5, lambda index: [], "no other sweep"),  # came while the server was starting, and stayed
    ([157_000] * 5, lambda index: ["GPU-1, 100, 9"] + ["GPU-1, 777, 9"] * (index > 2), "INVALID, the GPU processes changed"),
    ([], lambda index: [], "no GPU sample"),
])
def test_a_run_that_may_have_been_shared_is_not_scored(tmp_path, memory, apps, message):
    sweep(tmp_path / "j5-a", [157_000] * 9)
    with pytest.raises(ValueError, match=message):
        require_alone(sweep(tmp_path / "j7-a", memory, apps))


def test_only_a_steady_sweep_of_the_same_server_counts_for_comparison(tmp_path):
    sweep(tmp_path / "other-model", [157_000] * 5, model="n")
    sweep(tmp_path / "restless", [150_000, 157_000, 157_000])
    with pytest.raises(ValueError, match="no other sweep"):
        require_alone(sweep(tmp_path / "j7-a", [157_000] * 5))


def test_the_scorers_ask_first(tmp_path):
    """The J8 scorer on a COMPLETE sweep whose memory moved. The others call the same check at the same place."""
    from b200 import f1_clean_sweep as job
    from scripts import engine_sim_score, f2_rate_score, open_loop_score
    folder = sweep(tmp_path / "j8-a", [157_000, 172_000])
    cells = {cell.key: {"status": "complete"} for cell in job.schedule(443_536, "G")}
    (folder / "f1_grid_manifest.json").write_text(json.dumps(
        {"status": "COMPLETE", "settings": {**SERVER, "tier": "G"}, "kv_cache_tokens": 443_536, "cells": cells}))
    for ask in (open_loop_score.load, engine_sim_score.score, f2_rate_score.load):
        with pytest.raises(ValueError, match="memory moved"):
            ask(folder)


def test_a_probe_that_shared_memory_with_a_hidden_process_is_invalid(dgx):
    """The process list stays the same, because another container is not in it. Only the memory shows the visitor."""
    (dgx / "bin/nvidia-smi").write_text(
        '#!/bin/bash\ncase "$*" in *compute-apps*) echo "1, 9" ;; *memory.used\\ *) cut -d, -f1 "$HOME/gpu" ;; *) cat "$HOME/gpu" ;; esac\n')
    (dgx / "clone/scripts/prefix_sweep.py").write_text(
        "import sys, time\nfrom pathlib import Path\na = dict(zip(sys.argv[1::2], sys.argv[2::2]))\ngpu = Path.home() / 'gpu'\n"
        "for text in ('500, 0', '0, 0'):\n    time.sleep(0.3)\n    gpu.write_text(text + chr(10))\n"
        "Path(a['--out'], 'result.json').write_text('{}')\n")
    result = run(dgx, "run_probe.sh", "prefix")
    assert "INVALID" in result.stderr and (dgx / "sweeps/prefix-abc1234/invalid-result.json").exists()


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
    ran, summary = night()
    assert ran == ["j6", "j3"] and "J8: skipped, no tag on the newest main" in summary
    (tmp_path / "sweeps/j8-a").mkdir()
    (tmp_path / "sweeps/j8-a/f1_grid_manifest.json").write_text('{"status": "COMPLETE"}')
    ran, summary = night()
    assert ran[2:] == ["j6", "j3", "prefix"] and "J9: skipped, no tag on the newest main" in summary


def test_a_second_night_repeats_nothing_and_clears_the_way_for_stopped_jobs(night, tmp_path):
    def manifest(folder, name, status):
        (tmp_path / "sweeps" / folder).mkdir(parents=True)
        (tmp_path / "sweeps" / folder / name).write_text(json.dumps({"status": status}))
    manifest("j8-abc1234", "f1_grid_manifest.json", "INCOMPLETE")
    manifest("j3-abc1234", "f1_grid_manifest.json", "COMPLETE")
    manifest("dgx-f3-coalitions-old", "manifest.json", "completed")  # an older F3 test, without cases
    assert night()[0] == ["j8", "j6", "j9", "prefix"]
    left = sorted(path.name for path in (tmp_path / "sweeps").iterdir())
    assert "j8-abc1234" not in left and sum(name.startswith("stopped-") and name.endswith("j8-abc1234") for name in left) == 1
    manifest("dgx-f3-coalitions-new", "manifest.json", "completed")
    (tmp_path / "sweeps/dgx-f3-coalitions-new/coalitions").mkdir()
    (tmp_path / "sweeps/dgx-f3-coalitions-new/coalitions/f3_cases.jsonl").touch()
    ran, summary = night()
    assert ran[4:] == ["j9", "prefix"] and summary.count("not repeated") == 3


def test_look_goes_on_after_a_sweep_with_a_cut_line(tmp_path, capsys):
    broken = sweep(tmp_path / "a-stopped", [157_000])
    with (broken / "gpu_samples.jsonl").open("a") as file:
        file.write('{"cell": "c", "mem')
    sweep(tmp_path / "j5-a", [157_000, 157_020])
    look(tmp_path)
    assert capsys.readouterr().out.splitlines() == [
        "a-stopped: skipped, its samples cannot be read (a stopped sweep?)",
        "j5-a: process IDs in 0 of 2 samples, memory 157000 to 157020 MiB"]


@pytest.mark.parametrize(("during", "after", "status"), [(157_000, 0, "completed"), (157_616, 0, "completed"), (158_000, 0, "failed"), (157_000, 600, "failed")])
def test_j6_is_not_completed_if_someone_else_may_have_used_the_gpu(dgx, during, after, status):
    shutil.copy(ROOT / "scripts/dgx_f3_coalitions.sh", dgx / "clone/scripts")
    server = dgx / "clone/b200/full_sweep.sh"
    server.write_text(server.read_text().replace("&& $HF_HUB_OFFLINE == 1 ", "").replace("&& $CUDA_VISIBLE_DEVICES == 0 ", "")
                      .replace("trap 'touch", f"trap 'echo \"{after}, 0\" > \"$HOME/gpu\"; touch")
                      .replace("printf", "echo '157000, 0' > \"$HOME/gpu\"; printf", 1))
    (dgx / "clone/scripts/f3_cases.py").write_text(
        f"import time\nfrom pathlib import Path\ntime.sleep(0.3)\n(Path.home() / 'gpu').write_text('{during}, 0\\n')\ntime.sleep(0.3)\n")
    (dgx / "bin/sleep").write_text("#!/bin/bash\nexec /bin/sleep 0.05\n")
    (dgx / "bin/sleep").chmod(0o755)
    result = run(dgx, "dgx_f3_coalitions.sh", CASES="1")
    manifest, = (dgx / "sweeps").glob("dgx-f3-coalitions-*/manifest.json")
    assert json.loads(manifest.read_text())["status"] == status, result.stderr
    assert (result.returncode == 0) == (status == "completed") and ("INVALID" in result.stderr) == (status == "failed")


@pytest.mark.parametrize(("readings", "moved"), [
    ([172920] * 3 + [173536] * 9, False),            # J6 on 25 December 2026: our own server, once, at its first load
    ([172920, 173300, 173536, 173536], False),       # a reading in the middle of that step
    ([172920] * 5, False),
    ([172920] * 3 + [173536] * 3 + [174152] * 3, True),  # a second step
    ([172920] * 3 + [173536] * 3 + [172920] * 3, True),  # somebody came and left
    ([173536] * 3 + [172920] * 3, True),             # somebody left
    ([172920] * 3 + [174500] * 3, True),
    ([], True),
])
def test_our_own_server_may_grow_once(tmp_path, readings, moved):
    path = tmp_path / "gpu-memory.txt"
    path.write_text("\n".join(map(str, readings)))
    assert memory_file_moved(path, own_growth=True) == moved
    assert memory_file_moved(path) == (len(set(readings)) != 1)
