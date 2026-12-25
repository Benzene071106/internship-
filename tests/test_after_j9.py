import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="DGX launcher uses Linux tools")


@pytest.fixture
def queue(tmp_path):
    """Every fake test writes its name down and leaves a result, unless its name is in the file `fail`."""
    scripts = tmp_path / "clone/scripts"
    scripts.mkdir(parents=True)
    (tmp_path / "sweeps").mkdir()
    shutil.copy(ROOT / "scripts/after_j9.sh", scripts)
    (tmp_path / "job").write_text("""
echo "$1 ${SHARED_BASELINE_MIB:-none}" >> "$HOME/ran"
mkdir "$2" || exit 9
if grep -qx "$1" "$HOME/fail"; then exit 1; fi
mkdir -p "$(dirname "$2/$3")"; echo "$4" > "$2/$3"
""")
    (scripts / "run_probe.sh").write_text('r=result.json; [[ $1 != align ]] || r=align_probe.json; bash "$HOME/job" "$1${MODEL:+:$MODEL}" "$HOME/sweeps/$1-abc" $r x\n')
    (scripts / "dgx_f3_coalitions.sh").write_text(
        'f=$HOME/sweeps/dgx-f3-coalitions-$RANDOM; bash "$HOME/job" j6 $f coalitions/f3_cases.jsonl x && echo \'"status": "completed"\' > $f/manifest.json\n')
    python = """case $* in
*gpu_alone*) exit 0 ;;
*forecast.j3*) bash "$HOME/job" j3 "${@: -1}" f1_grid_manifest.json '"status": "COMPLETE"' ;;
*scorecard_gpu*) bash "$HOME/job" scorecard "${@: -1}" gpu.json x ;;
esac"""
    (tmp_path / "bin").mkdir()
    for name, body in {"nvidia-smi": 'cat "$HOME/gpu"', "git": "echo abc1234", "python3": python, "vllm": ":", "pgrep": "exit 1"}.items():
        (tmp_path / "bin" / name).write_text("#!/bin/bash\n" + body + "\n")
        (tmp_path / "bin" / name).chmod(0o755)
    (tmp_path / "gpu").write_text("15324, 0\n")

    def run(*args, fail="", **env):
        (tmp_path / "fail").write_text(fail + "\n")
        base = {k: v for k, v in os.environ.items() if k not in ("HF_HOME", "MODEL", "SHARED_BASELINE_MIB")}
        result = subprocess.run(["bash", scripts / "after_j9.sh", *args], capture_output=True, text=True, timeout=60, env={
            **base, "HOME": str(tmp_path), "PATH": f"{tmp_path}/bin:/usr/bin:/bin", "SAMPLE_S": "0", "QUIET_SAMPLES": "2", **env})
        ran = tmp_path / "ran"
        return ran.read_text().splitlines() if ran.exists() else [], result.stdout
    return run


def test_every_test_runs_once_and_a_second_start_repeats_nothing(queue, tmp_path):
    (tmp_path / "hf/hub/models--Qwen--Qwen3-30B-A3B-FP8/snapshots/a").mkdir(parents=True)
    (tmp_path / "hf/hub/models--Qwen--Qwen3-30B-A3B-FP8/snapshots/a/config.json").write_text("{}")
    ran, out = queue()
    assert ran == [f"{name} 15324" for name in ("align", "j6", "j3", "prefix", "scorecard", "model:Qwen/Qwen3-30B-A3B-FP8")]
    assert out.count("has a result") == 6
    assert queue()[0] == ran


def test_a_test_without_a_result_gets_three_starts_and_does_not_stop_the_next(queue, tmp_path):
    ran, out = queue(fail="j3")
    assert [line.split()[0] for line in ran] == ["align", "j6", "j3", "j3", "j3", "prefix", "scorecard"]
    assert "j3: NO valid result" in out and "model: skipped" in out
    assert len(list((tmp_path / "sweeps").glob("*j3-abc1234"))) == 3


def test_an_empty_gpu_uses_the_original_gate_and_a_busy_one_is_not_touched(queue, tmp_path):
    (tmp_path / "gpu").write_text("21418, 99\n")
    assert queue(WAIT_HOURS="0")[0] == []
    (tmp_path / "gpu").write_text("936, 0\n")
    assert queue()[0][0] == "align none"


def test_the_holiday_runner_repeats_only_what_has_no_result_with_one_start_each(queue, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    assert queue("align", "prefix", "--out", str(out), fail="prefix")[0] == ["align 15324", "prefix 15324"]
    assert not (out / "result.json").exists()
    assert queue("align", "prefix", "--out", str(out), "--resume")[0] == ["align 15324", "prefix 15324", "prefix 15324"]
    assert (out / "result.json").exists()
