import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(sys.platform != "linux", reason="a launcher for the GPU host")
def test_only_missing_cells_are_measured_again_and_nothing_is_scored(tmp_path):
    clone, tools = tmp_path / "clone/scripts", tmp_path / "bin"
    clone.mkdir(parents=True)
    tools.mkdir()
    shutil.copy(ROOT / "scripts/fill_cells.sh", clone)
    for name in ("disturbed-j7-d5050e2", "j7-early", "j8-5fb5fa3", "cells-j7"):
        (tmp_path / "sweeps" / name).mkdir(parents=True)
        (tmp_path / "sweeps" / name / "f1_grid_manifest.json").write_text("{}" if name == "j7-early" else '{"kv_cache_tokens": 1}')
    commands = {"nvidia-smi": "echo 15324, 0", "git": ":", "vllm": ":", "pgrep": "exit 1", "python3": """
echo "$*" >> "$HOME/calls"
[[ $2 == b200.clean_cells ]] || { mkdir -p "${@: -1}"; echo kv_cache_tokens > "${@: -1}/f1_grid_manifest.json"; exit 0; }
[[ $* == *fill-j7-* ]] && exit 0  # J7 is whole after one round.
[[ $* == *j8-* ]] && exit 1  # J8 cannot be filled.
exit 3"""}
    for name, text in commands.items():
        (tools / name).write_text("#!/bin/bash\n" + text + "\n")
        (tools / name).chmod(0o755)
    result = subprocess.run(["bash", clone / "fill_cells.sh"], capture_output=True, text=True, timeout=30,
                            env={**os.environ, "HOME": str(tmp_path), "PATH": f"{tools}:{os.environ['PATH']}", "QUIET_SAMPLES": "2", "SAMPLE_S": "0"})
    assert result.returncode == 0, result.stdout + result.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    assert [call.split()[1] for call in calls] == ["b200.clean_cells", "b200.f1_clean_sweep", "b200.clean_cells", "b200.clean_cells"]
    assert "--tier F" in calls[1] and "--fill " + str(tmp_path / "sweeps/disturbed-j7-d5050e2") + " --allocation" in calls[1]
    assert "j7: every cell counts" in result.stdout and "j8: not filled" in result.stdout


@pytest.mark.skipif(sys.platform != "linux", reason="a launcher for the GPU host")
def test_j9_waits_for_the_fill_and_is_filled_afterwards(tmp_path):
    clone, tools = tmp_path / "clone/scripts", tmp_path / "bin"
    clone.mkdir(parents=True)
    tools.mkdir()
    shutil.copy(ROOT / "scripts/j9_after_fill.sh", clone)
    for name, status in (("j8-5fb5fa3", "INCOMPLETE"), ("fill-j8-1", "COMPLETE")):
        (tmp_path / "sweeps" / name).mkdir(parents=True)
        (tmp_path / "sweeps" / name / "f1_grid_manifest.json").write_text(f'{{"status": "{status}"}}')
    (clone / "queue_open_loop.sh").write_text('echo "j9 $JOB $TIER $SHARED_BASELINE_MIB $1" >> "$HOME/calls"; exit 1\n')
    (clone / "fill_cells.sh").write_text('echo fill >> "$HOME/calls"\n')
    commands = {"git": ":", "sleep": ":", "pgrep": 'echo wait >> "$HOME/calls"; [[ $(wc -l < "$HOME/calls") -lt 3 ]]'}
    for name, text in commands.items():
        (tools / name).write_text("#!/bin/bash\n" + text + "\n")
        (tools / name).chmod(0o755)
    subprocess.run(["bash", clone / "j9_after_fill.sh"], timeout=30, check=True,
                   env={**os.environ, "HOME": str(tmp_path), "PATH": f"{tools}:{os.environ['PATH']}"})
    assert (tmp_path / "calls").read_text().splitlines() == ["wait"] * 3 + [f"j9 j9 H 15324 {tmp_path}/sweeps/fill-j8-1", "fill"]
