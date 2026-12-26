import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="runs on the DGX")


@pytest.fixture
def dgx(tmp_path):
    """python3 stands in for the sweep and for the count of the cells, whose exit code is in ~/cells."""
    for name, body in {
        "vllm": "", "nvidia-smi": "echo 15324, 0", "pgrep": "exit 1",
        "python3": 'echo "${@/#$HOME\\//}" >> "$HOME/calls"; if [[ $2 == b200.clean_cells ]]; then exit "$(cat "$HOME/cells")"; fi',
    }.items():
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)
    (tmp_path / "sweeps").mkdir()
    (tmp_path / "cells").write_text("3")

    def run(*args):
        (tmp_path / "calls").write_text("")
        code = subprocess.run(["bash", str(ROOT / "scripts/holiday_sweeps.sh"), "--out", str(tmp_path / "out"), "--resume", *args], timeout=30, env={
            **os.environ, "HOME": str(tmp_path), "PATH": f"{tmp_path}/bin:{os.environ['PATH']}", "SAMPLE_S": "0", "QUIET_SAMPLES": "2",
            "END_BY": "now + 9 hours"}).returncode
        return code, (tmp_path / "calls").read_text().splitlines()
    return tmp_path, run


def measured(home, name):
    path = home / "sweeps" / name / "f1_grid_manifest.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"kv_cache_tokens": 1}))


def test_j9_is_measured_if_its_own_queue_did_not(dgx):
    home, run = dgx
    code, calls = run("--j9")
    assert code == 3 and len(calls) == 1 and "--tier H" in calls[0] and "sweeps/j9-" in calls[0]
    assert not (home / "out/result.json").exists()


def test_j9_that_is_already_there_is_not_measured_again(dgx):
    home, run = dgx
    measured(home, "j9-8cdaee4")
    measured(home, "fill-j9-a")
    (home / "cells").write_text("0")
    code, calls = run("--j9")
    assert code == 0 and calls == ["-m b200.clean_cells sweeps/j9-8cdaee4 sweeps/fill-j9-a"]
    assert json.loads((home / "out/result.json").read_text()) == {"j9": "every cell is settled", "scored": False}


def test_a_visited_j9_measures_only_what_is_missing(dgx):
    home, run = dgx
    measured(home, "j9-8cdaee4")
    code, calls = run("--j9")
    assert code == 3 and "--fill sweeps/j9-8cdaee4" in calls[1]


def test_j12_is_measured_only_with_its_option(dgx):
    code, calls = dgx[1]("--j12")
    assert code == 3 and len(calls) == 1 and "--tier K" in calls[0] and "sweeps/j12-" in calls[0]


def test_without_the_option_j11_comes_first(dgx):
    assert "--tier J" in dgx[1]()[1][0]
