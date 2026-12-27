import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from b200 import f1_clean_sweep as job
from scripts import j11_draw, j11_f2_score as score
from twinloop import f2_v4 as v4

ROOT = Path(__file__).resolve().parents[1]
CONFIG = v4.load_config()
KV = score.STARTUP_KV


def test_the_cells_are_the_public_draw():
    assert j11_draw.main([]) == 0


def test_the_cells_are_new_and_inside_the_measured_region():
    cells = job.schedule(KV, "J")
    earlier = {c.shape for t in "ABCDEFGHI" for c in job.schedule(KV, t)}
    shapes = {c.shape for c in cells}
    assert len({c.key for c in cells}) == 108 and len(shapes) == 18 and not shapes & (earlier | {(1024, 256), (512, 128)})
    count = [score.group(c) for c in cells]
    assert [count.count(name) for name in score.TARGETS] == [54, 18, 36]
    assert all(v4.supported(*c.shape, c.rate or c.concurrency, CONFIG["engine"], bool(c.rate)) is None for c in cells)


def test_the_plan_shows_the_estimates_of_the_code():
    assert score.table(CONFIG) in (ROOT / "docs/evidence/j11_prereg.md").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def estimates():
    return {c.key: (score.group(c), score.estimate(c, CONFIG, KV)) for c in job.schedule(KV, "J")}


def measured(estimates, value):
    return {key: {m: value(e) for m, e in ranges.items()} for key, (_, ranges) in estimates.items()}


def test_scorer_passes_good_cells_and_fails_bad_ones(estimates, monkeypatch):
    monkeypatch.setattr(score, "estimate", lambda cell, *_: estimates[cell.key][1])
    good = score.verdicts(measured(estimates, lambda e: e.point), CONFIG)
    assert all(r["verdict"] == "PASS" and r["wrong_pass"] == 0 and r["covered"] == r["values"] for r in good.values())
    slow = score.verdicts(measured(estimates, lambda e: e.upper * 1.4), CONFIG)
    assert all(r["verdict"] == "FAIL" and r["covered"] == 0 for r in slow.values())
    fast = score.verdicts(measured(estimates, lambda e: e.lower * 0.2), CONFIG)
    assert not any(r["conditions"]["accurate_when_decided"] for r in fast.values())


def test_a_failed_cell_is_a_miss(estimates, monkeypatch):
    monkeypatch.setattr(score, "estimate", lambda cell, *_: estimates[cell.key][1])
    values = measured(estimates, lambda e: e.point)
    key = next(k for k, (name, e) in estimates.items() if name == "random" and v4.judge(e["ttft"], 3.0) == "PASS")
    values[key] = {"ttft": math.inf, "itl": math.inf}
    result = score.verdicts(values, CONFIG)
    assert result["random"]["verdict"] == "FAIL" and result["random"]["failed_cells"] == 1 and result["random"]["wrong_pass"] >= 2
    assert result["light"]["verdict"] == result["heavy"]["verdict"] == "PASS"
    json.dumps(result, allow_nan=False)


def test_scorer_reads_only_the_combined_folder(tmp_path, monkeypatch):
    looks = []
    monkeypatch.setattr(score, "require_alone", looks.append)
    cells = {}
    for number, c in enumerate(job.schedule(KV, "J")):
        cells[c.key] = {"status": "incomplete" if number == 0 else "complete", "point": f"{number}.csv"}
        (tmp_path / f"{number}.csv").write_text("valid,ttft_p95_s_client,itl_p95_s_client\nTrue,1.5,0.04\n", encoding="utf-8")
    manifest = {"status": "COMPLETE", "settings": {"tier": "J"}, "kv_cache_tokens": KV, "cells": cells}
    path = tmp_path / "f1_grid_manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    values, tokens = score.load(tmp_path)
    assert tokens == KV and looks == [tmp_path] and list(values.values())[:2] == [{"ttft": math.inf, "itl": math.inf}, {"ttft": 1.5, "itl": 0.04}]
    for change in ({"status": "INCOMPLETE"}, {"settings": {"tier": "I"}}, {"cells": dict(list(cells.items())[1:])},
                   {"cells": {**cells, next(iter(cells)): {"status": "pending"}}}):
        path.write_text(json.dumps({**manifest, **change}), encoding="utf-8")
        with pytest.raises(ValueError, match="COMPLETE"):
            score.load(tmp_path)


@pytest.fixture
def rounds(tmp_path):
    """The real launcher. clean_cells answers with the code in the file `left`; a sweep writes its arguments down."""
    scripts = tmp_path / "clone/scripts"
    scripts.mkdir(parents=True)
    (tmp_path / "bin").mkdir()
    (tmp_path / "sweeps").mkdir()
    shutil.copy(ROOT / "scripts/holiday_sweeps.sh", scripts)
    python = """case $2 in
b200.clean_cells) [[ $* != *j11-* ]] || exit $(cat "$HOME/left"); exit 0 ;;
b200.f1_clean_sweep) echo "${SHARED_BASELINE_MIB:-none} $*" >> "$HOME/ran"; [[ ! -e $HOME/slow ]] || exec sleep 30 ;;
esac"""
    for name, body in {"nvidia-smi": 'cat "$HOME/gpu"', "git": "echo abc1234", "python3": python, "vllm": ":", "pgrep": "exit 1"}.items():
        (tmp_path / "bin" / name).write_text("#!/bin/bash\n" + body + "\n")
        (tmp_path / "bin" / name).chmod(0o755)
    (tmp_path / "gpu").write_text("15324, 0\n")

    def command(*args, **env):
        return {"args": ["bash", str(scripts / "holiday_sweeps.sh"), *args], "text": True, "env": {
            **os.environ, "HOME": str(tmp_path), "PATH": f"{tmp_path}/bin:/usr/bin:/bin", "SAMPLE_S": "0", "QUIET_SAMPLES": "2", "END_BY": "2100-01-01", **env}}
    return command


def ran(folder):
    return (folder / "ran").read_text().splitlines() if (folder / "ran").exists() else []


def add_run(folder, name="j11-1"):
    (folder / "sweeps" / name).mkdir()
    (folder / "sweeps" / name / "f1_grid_manifest.json").write_text('{"kv_cache_tokens": 1}')


linux = pytest.mark.skipif(sys.platform != "linux", reason="a launcher for the GPU host")


@linux
def test_one_call_is_one_round_and_the_next_one_goes_on(rounds, tmp_path):
    assert subprocess.run(**rounds(), timeout=30).returncode == 3
    assert "15324 -m b200.f1_clean_sweep --tier J" in ran(tmp_path)[0] and "--max-cells 30" in ran(tmp_path)[0] and "--fill" not in ran(tmp_path)[0]
    add_run(tmp_path)
    (tmp_path / "left").write_text("3")
    (tmp_path / "gpu").write_text("936, 0\n")  # The other tenant has left.
    assert subprocess.run(**rounds("--resume"), timeout=30).returncode == 3
    assert ran(tmp_path)[1].startswith("none ") and ran(tmp_path)[1].endswith(f"--fill {tmp_path}/sweeps/j11-1")


@linux
@pytest.mark.parametrize("verdict,runs_j10", [("CONFIRMED", True), ("MIXED", True), ("REFUTED", False), (None, False)])
def test_j10_waits_for_j11_and_needs_the_alignment_result(rounds, tmp_path, verdict, runs_j10):
    add_run(tmp_path)
    (tmp_path / "left").write_text("0")
    if verdict:
        (tmp_path / "sweeps/align-1").mkdir()
        (tmp_path / "sweeps/align-1/align_probe.json").write_text(json.dumps({"verdict": verdict}, indent=2))
    out = tmp_path / "out"
    assert subprocess.run(**rounds("--out", str(out)), timeout=30).returncode == (3 if runs_j10 else 0)
    assert ["--tier I" in line for line in ran(tmp_path)] == [True] * runs_j10
    if runs_j10:
        add_run(tmp_path, "j10-1")
        assert not out.exists() and subprocess.run(**rounds("--out", str(out), "--resume"), timeout=30).returncode == 0
    assert set(json.loads((out / "result.json").read_text())) == {"j11", "j10", "scored"}


@linux
def test_no_round_starts_too_late_or_after_the_stop_file_and_an_error_needs_a_person(rounds, tmp_path):
    assert subprocess.run(**rounds(END_BY="now + 20 minutes"), timeout=30).returncode == 4 and not ran(tmp_path)
    assert subprocess.run(**rounds(END_BY="now + 60 minutes"), timeout=30).returncode == 3 and "--max-cells 6" in ran(tmp_path)[0]
    (tmp_path / "holiday.stop").touch()
    assert subprocess.run(**rounds(), timeout=30).returncode == 4 and len(ran(tmp_path)) == 1
    add_run(tmp_path)
    (tmp_path / "left").write_text("1")
    assert subprocess.run(**rounds("--out", str(tmp_path / "out")), timeout=30).returncode == 1 and not (tmp_path / "out").exists()


@linux
def test_sigterm_reaches_our_sweep(rounds, tmp_path):
    (tmp_path / "slow").touch()
    process = subprocess.Popen(**rounds())
    for _ in range(100):
        if ran(tmp_path):
            break
        try:
            process.wait(0.1)
        except subprocess.TimeoutExpired:
            pass
    process.terminate()
    assert process.wait(10) == 143
