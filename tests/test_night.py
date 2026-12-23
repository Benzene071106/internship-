import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/night.sh"
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="DGX launcher uses Linux tools")


@pytest.fixture
def night(tmp_path):
    """Every job only writes its name down. A job named in the file `fail` exits with 1; J8 leaves a COMPLETE sweep unless it fails."""
    (tmp_path / "clone/scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, tmp_path / "clone/scripts")
    (tmp_path / "job").write_text("""
echo "$1" >> "$HOME/ran"
if grep -qx "$1" "$HOME/fail"; then exit 1; fi
if [[ $1 == j8 ]]; then mkdir -p "$HOME/sweeps/j8-a"; echo '{"status": "COMPLETE"}' > "$HOME/sweeps/j8-a/f1_grid_manifest.json"; fi
""")
    for name, job in {"queue_open_loop": "${JOB:-j8}", "dgx_f3_coalitions": "j6", "run_probe": "$1"}.items():
        (tmp_path / f"clone/scripts/{name}.sh").write_text(f'bash "$HOME/job" "{job}"\n')
    for name, body in {"nvidia-smi": 'cat "$HOME/gpu"', "git": "echo abc1234", "python3": 'bash "$HOME/job" j3'}.items():
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)
    (tmp_path / "gpu").write_text("0, 0\n")
    (tmp_path / "sweeps/j7-a").mkdir(parents=True)
    (tmp_path / "sweeps/j7-a/f1_grid_manifest.json").write_text('{"status": "COMPLETE"}')

    def run(fail="", **env):
        (tmp_path / "fail").write_text(fail + "\n")
        result = subprocess.run(["bash", str(tmp_path / "clone/scripts/night.sh")], capture_output=True, text=True, timeout=30,
                                env={**os.environ, "HOME": str(tmp_path), "PATH": f"{tmp_path}/bin:/usr/bin:/bin",
                                     "SAMPLE_S": "0", "POLL_S": "0", **env})
        ran = tmp_path / "ran"
        return ran.read_text().split() if ran.exists() else [], result.stdout.split("night: done\n")[1]
    return run


def test_runs_every_job_in_order(night):
    ran, summary = night()
    assert ran == ["j8", "j6", "j3", "j9", "prefix"] and summary.count("exit code 0") == 5


def test_a_failed_job_does_not_stop_the_next(night):
    ran, summary = night(fail="j6")
    assert ran == ["j8", "j6", "j3", "j9", "prefix"] and "J6: exit code 1" in summary


def test_without_j8_its_followers_are_skipped(night):
    ran, summary = night(fail="j8")
    assert ran == ["j8", "j6", "j3"] and "J8 is not COMPLETE" in summary


def test_without_j7_only_the_independent_jobs_run(night, tmp_path):
    shutil.rmtree(tmp_path / "sweeps/j7-a")
    assert night()[0] == ["j6", "j3"]


def test_a_gpu_in_use_is_never_touched(night, tmp_path):
    (tmp_path / "gpu").write_text("16000, 0\n")
    ran, summary = night(WAIT_HOURS="0")
    assert ran == [] and summary.count("skipped") == 4


def test_j8_may_follow_an_older_sweep_when_j7_stopped(night, tmp_path):
    (tmp_path / "sweeps/j7-a/f1_grid_manifest.json").write_text('{"status": "INCOMPLETE"}')
    (tmp_path / "sweeps/onerun-a").mkdir()
    (tmp_path / "sweeps/onerun-a/f1_grid_manifest.json").write_text('{"status": "COMPLETE"}')
    assert night()[0][:4] == ["j8", "j6", "j3", "j9"]


@pytest.mark.parametrize(("j7", "follows"), [("COMPLETE", "j7-a"), ("INCOMPLETE", "onerun-a")])
def test_j8_starts_when_j7_ends_in_either_way(tmp_path, j7, follows):
    (tmp_path / "clone/scripts").mkdir(parents=True)
    shutil.copy(SCRIPT.with_name("j8_after_j7.sh"), tmp_path / "clone/scripts")
    (tmp_path / "clone/scripts/queue_open_loop.sh").write_text('echo "J8 after $1"\n')
    for name, status in (("j7-a", j7), ("onerun-a", "COMPLETE")):
        (tmp_path / "sweeps" / name).mkdir(parents=True)
        (tmp_path / "sweeps" / name / "f1_grid_manifest.json").write_text(json.dumps({"status": status}))
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/pgrep").write_text('#!/bin/bash\necho x >> "$HOME/asked"; (( $(wc -l < "$HOME/asked") < 3 ))\n')
    (tmp_path / "bin/pgrep").chmod(0o755)
    result = subprocess.run(["bash", tmp_path / "clone/scripts/j8_after_j7.sh"], capture_output=True, text=True, timeout=30,
                            env={**os.environ, "HOME": str(tmp_path), "PATH": f"{tmp_path}/bin:/usr/bin:/bin", "POLL_S": "0"})
    assert result.stdout.endswith(f"J8 after {tmp_path}/sweeps/{follows}\n") and (tmp_path / "asked").read_text().count("x") == 3
