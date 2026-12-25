import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="DGX launcher uses Linux tools")
MODEL = "org/other-model"


@pytest.fixture
def dgx(tmp_path):
    """A home folder like the DGX's, with fake tools. `scripts/*.py` of the clone only write down how they were called."""
    clone = tmp_path / "clone"
    (clone / "scripts").mkdir(parents=True)
    (clone / "b200").mkdir()
    for name in ("run_probe.sh", "align_probe.sh", "gpu_alone.py"):
        shutil.copy(ROOT / "scripts" / name, clone / "scripts")
    for name, result in {"align_probe": "align_probe.json", "prefix_sweep": "result.json", "model_sweep": "result.json"}.items():
        (clone / f"scripts/{name}.py").write_text(
            "import json, sys\nfrom pathlib import Path\nargs = dict(zip(sys.argv[1::2], sys.argv[2::2]))\n"
            f"Path(args['--out'], {result!r}).write_text(json.dumps(args))\n")
    (clone / "b200/full_sweep.sh").write_text("""
[[ $QUEUE_SERVER_ONLY == 1 && $CUDA_VISIBLE_DEVICES == 0 && $HF_HUB_OFFLINE == 1 ]] || exit 1
trap 'touch "$HOME/stopped"; exit 0' TERM
mkdir -p "$OUT"
echo "$MODEL $MAX_SEQS" > "$HOME/launched"
printf '%s\\n' http://127.0.0.1:8000 alias 1 0 GPU-1 /the/vllm.log > "$OUT/queue-server.ready"
while :; do sleep 0.05; done
""")
    for name, body in {"vllm": "exit 0", "nvidia-smi": 'if [[ $* == *memory.used\ * ]]; then cut -d, -f1 "$HOME/gpu"; else cat "$HOME/gpu"; fi', "pgrep": 'cat "$HOME/jobs" 2>/dev/null',
                       "git": "[[ $1 == status ]] || echo abc1234"}.items():
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)
    (tmp_path / "gpu").write_text("0, 0\n")
    for sweep in ("j7", "j8"):
        (tmp_path / f"sweeps/{sweep}-abc").mkdir(parents=True)
        (tmp_path / f"sweeps/{sweep}-abc/f1_grid_manifest.json").write_text('{"status": "COMPLETE"}')
    (tmp_path / "sweeps/align-abc").mkdir()
    (tmp_path / "sweeps/align-abc/align_probe.json").write_text("{}")
    config = tmp_path / "hf/hub/models--org--other-model/snapshots/1/config.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"architectures": ["OtherMoeForCausalLM"]}')
    return tmp_path


def run(home, *command, **env):
    base = {k: v for k, v in os.environ.items() if k not in ("HF_HOME", "MODEL")}
    return subprocess.run(["bash", str(home / "clone/scripts" / command[0]), *command[1:]], capture_output=True, text=True, timeout=30,
                          env={**base, "HOME": str(home), "SAMPLE_S": "0",
                               "PATH": f"{home}/bin:{Path(sys.executable).parent}:/usr/bin:/bin", **env})


@pytest.mark.parametrize(("probe", "model", "seqs"), [("prefix", "Qwen/Qwen3-32B-FP8", 2048), ("model", MODEL, 2048)])
def test_a_launch_runs_the_probe_once_and_stops_its_server(dgx, probe, model, seqs):
    first = run(dgx, "run_probe.sh", probe, MODEL=MODEL)
    assert first.returncode == 0, first.stderr
    out = dgx / f"sweeps/{probe}-abc1234"
    assert json.loads((out / "result.json").read_text()) == {
        "--base": "http://127.0.0.1:8000", "--model": model, "--vllm-log": "/the/vllm.log", "--out": str(out)}
    assert (dgx / "launched").read_text() == f"{model} {seqs}\n" and (dgx / "stopped").exists()
    again = run(dgx, "run_probe.sh", probe, MODEL=MODEL)
    assert again.returncode == 1 and "scored once" in again.stderr


def test_the_alignment_probe_keeps_its_own_command(dgx):
    shutil.rmtree(dgx / "sweeps/align-abc")
    shutil.rmtree(dgx / "sweeps/j8-abc")
    result = run(dgx, "align_probe.sh")
    assert result.returncode == 0, result.stderr
    assert (dgx / "sweeps/align-abc1234/align_probe.json").exists()


@pytest.mark.parametrize("broken", [False, True])
def test_a_missing_alignment_result_is_measured_first_but_does_not_block_the_others(dgx, broken):
    shutil.rmtree(dgx / "sweeps/align-abc")
    if broken:
        (dgx / "clone/scripts/align_probe.py").write_text("raise SystemExit(1)")
    result = run(dgx, "run_probe.sh", "prefix")
    assert result.returncode == 0, result.stderr
    assert (dgx / "sweeps/align-abc1234/align_probe.json").exists() != broken
    assert (dgx / "sweeps/prefix-abc1234/result.json").exists()


def remove(name):
    return lambda home: shutil.rmtree(home / name)


def write(name, text):
    return lambda home: (home / name).write_text(text)


CONFIG = "hf/hub/models--org--other-model/snapshots/1/config.json"


@pytest.mark.parametrize(("probe", "change", "message"), [
    ("align", remove("sweeps/j7-abc"), "J7 is not COMPLETE"),
    ("align", write("sweeps/j7-abc/f1_grid_manifest.json", '{"status": "INCOMPLETE"}'), "J7 is not COMPLETE"),
    ("prefix", remove("sweeps/j8-abc"), "J8 is not COMPLETE"),
    ("prefix", write("gpu", "16000, 0\n"), "the GPU is in use"),
    ("prefix", write("gpu", "0, 40\n"), "the GPU is in use"),
    ("prefix", write("jobs", "7 bash scripts/queue_open_loop.sh\n"), "is waiting for the GPU"),
    ("model", remove("hf"), "not on this machine"),
    ("model", write(CONFIG, '{"architectures": ["Qwen3ForCausalLM"]}'), "already measured"),
    ("other", lambda home: None, "say which probe"),
])
def test_refuses_before_it_starts_anything(dgx, probe, change, message):
    (dgx / "sweeps/align-abc").rename(dgx / "sweeps/align-old") if probe == "align" else None
    change(dgx)
    result = run(dgx, "run_probe.sh", probe, MODEL=MODEL)
    assert result.returncode == 1 and message in result.stderr
    assert not (dgx / "launched").exists()


def test_a_new_process_on_the_gpu_makes_the_run_invalid(dgx):
    script = dgx / "clone/scripts/prefix_sweep.py"
    script.write_text(script.read_text() + f"Path({str(dgx / 'gpu')!r}).write_text('99, 0\\n')\n")
    result = run(dgx, "run_probe.sh", "prefix")
    assert result.returncode == 1 and "INVALID" in result.stderr and (dgx / "stopped").exists()
