import json
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "dgx_fairness.sh"
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="DGX launcher uses Linux tools")


def executable(path, body):
    path.write_text("#!/usr/bin/env bash\nset -eu\n" + body, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def fake_dgx(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(SCRIPT, scripts / SCRIPT.name)
    b200 = tmp_path / "b200"
    b200.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    for name in ("PORT", "FORCE", "DRY_RUN", "FUNCTIONAL"):
        monkeypatch.delenv(name, raising=False)

    executable(bin_dir / "nvidia-smi", '''
[[ $* == "-i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits" ]]
n=1
if [[ -e $HOME/sample-count ]]; then n=$(($(cat "$HOME/sample-count") + 1)); fi
echo "$n" > "$HOME/sample-count"
if (( n > 3 )); then [[ -e $HOME/stopped ]]; fi
sed -n "${n}p" "$HOME/readings"
''')
    executable(bin_dir / "vllm", "exit 0\n")
    executable(bin_dir / "sleep", '''
if [[ $1 == 5 ]]; then
  echo "$1" >> "$HOME/sample-delays"
else
  /bin/sleep 0.02
fi
''')
    executable(b200 / "full_sweep.sh", '''
[[ $MODEL == Qwen/Qwen3-32B-FP8 && $QUEUE_SERVER_ONLY == 1 ]]
touch "$HOME/launched"
trap 'touch "$HOME/stopped"; exit 0' TERM
mkdir -p "$OUT"
echo http://127.0.0.1:8000 > "$OUT/queue-server.ready"
while :; do /bin/sleep 0.02; done
''')
    (scripts / "fairness.py").write_text('''
from pathlib import Path
import json
import sys

args = sys.argv[1:]
out = Path(args[args.index("--out") + 1])
out.mkdir()
(out / "args.json").write_text(json.dumps(args), encoding="utf-8")
''', encoding="utf-8")

    def run(*readings, env=None):
        (tmp_path / "readings").write_text("\n".join(readings) + "\n", encoding="utf-8")
        import os
        result = subprocess.run(["bash", str(scripts / SCRIPT.name)], capture_output=True,
                                text=True, timeout=15, env={**os.environ, **(env or {})})
        out, = (tmp_path / "sweeps").glob("dgx-fairness-*-??????")
        return result, out

    return run


@pytest.mark.parametrize("unsafe", ["2049, 0", "4096, 0", "0, 30"])
def test_gate_checks_every_reading_before_launch(fake_dgx, tmp_path, unsafe):
    result, _ = fake_dgx("0, 0", unsafe, "0, 0")
    assert result.returncode != 0
    assert "GPU preflight refused" in result.stderr
    assert (tmp_path / "sample-count").read_text().strip() == "3"
    assert (tmp_path / "sample-delays").read_text().split() == ["5", "5"]
    assert not (tmp_path / "launched").exists()


@pytest.mark.parametrize(("last_util", "label"), [(10, "B200 (DGX)"), (11, "B200 (DGX) shared-GPU")])
def test_gate_boundaries_post_samples_and_archive(fake_dgx, tmp_path, last_util, label):
    before = ["2048, 10", "0, 0", "32, 5"]
    after = ["100, 0", "100, 3", f"100, {last_util}"]
    result, out = fake_dgx(*before, *after)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "sample-delays").read_text().split() == ["5"] * 4
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["label"] == label
    assert manifest["gpu_before_raw"] == before
    assert manifest["gpu_after_raw"] == after
    for flood in (100, 150):
        args = json.loads((out / f"flood{flood}" / "args.json").read_text())
        assert dict(zip(args[::2], args[1::2])) == {
            "--upstream": "http://127.0.0.1:8000", "--model": "Qwen/Qwen3-32B-FP8",
            "--flood": str(flood), "--prompt-words": "256", "--max-tokens": "128",
            "--label": "B200 (DGX)", "--out": str(out / f"flood{flood}"),
        }
    with ZipFile(out.with_name(out.name + ".zip")) as archive:
        assert json.loads(archive.read(f"{out.name}/manifest.json")) == manifest


def test_floods_and_distinct_prompts_are_passed_and_recorded(fake_dgx, tmp_path):
    result, out = fake_dgx(*["0, 0"] * 6, env={"FLOODS": "100 150 300", "DISTINCT_PROMPTS": "1"})
    assert result.returncode == 0, result.stderr
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["floods"] == [100, 150, 300] and manifest["distinct_prompts"] is True
    for flood in (100, 150, 300):
        args = json.loads((out / f"flood{flood}" / "args.json").read_text())
        assert "--distinct-prompts" in args and args[args.index("--flood") + 1] == str(flood)


def test_default_run_records_no_distinct_prompts(fake_dgx, tmp_path):
    result, out = fake_dgx(*["0, 0"] * 6)
    assert result.returncode == 0, result.stderr
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["floods"] == [100, 150] and manifest["distinct_prompts"] is False


@pytest.mark.parametrize("env", [{"FLOODS": "100 abc"}, {"FLOODS": "0"}, {"FLOODS": "100  150"}, {"DISTINCT_PROMPTS": "2"}])
def test_bad_options_fail_before_any_gpu_sample(tmp_path, env, fake_dgx):
    import os, subprocess
    (tmp_path / "readings").write_text("0, 0\n" * 6, encoding="utf-8")
    script = tmp_path / "scripts" / "dgx_fairness.sh"
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=15,
                            env={**os.environ, **env})
    assert result.returncode != 0
    assert not (tmp_path / "sample-count").exists() and not (tmp_path / "launched").exists()


def test_missing_vllm_fails_before_gpu_sample_or_output(fake_dgx, tmp_path):
    import subprocess
    (tmp_path / "bin" / "vllm").unlink()
    (tmp_path / "readings").write_text("0, 0\n" * 6, encoding="utf-8")
    result = subprocess.run(["bash", str(tmp_path / "scripts" / "dgx_fairness.sh")], capture_output=True,
                            text=True, timeout=15)
    assert result.returncode != 0 and "vllm is not on PATH" in result.stderr
    assert not (tmp_path / "sample-count").exists() and not (tmp_path / "launched").exists()
    assert not (tmp_path / "sweeps").exists()
