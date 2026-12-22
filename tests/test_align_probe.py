import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts import align_probe as probe
from stress.mock_vllm import serve

ROOT = Path(__file__).resolve().parents[1]


def samples(slowdown):
    return [(base + offset, 0.1 * (slowdown if offset % 4 else 1)) for base in probe.BASES for offset in probe.OFFSETS] * probe.REPEATS


@pytest.mark.parametrize(("slowdown", "verdict"), [(3, "CONFIRMED"), (1.5, "MIXED"), (1.05, "REFUTED")])
def test_verdicts(slowdown, verdict):
    assert probe.score(samples(slowdown))["verdict"] == verdict


def test_one_fast_length_is_enough_to_withhold_the_confirmation():
    assert probe.score([(n, 0.1 if n == 2050 else s) for n, s in samples(3)])["verdict"] == "MIXED"


def test_missing_samples_are_not_scored():
    with pytest.raises(ValueError, match="nothing is scored"):
        probe.score(samples(3)[1:])


def test_lengths_fit_the_server_and_are_interleaved():
    _, order = probe.schedule()
    assert max(order) + 1 <= 4096 and len(order) == 400 and order[:20] != sorted(order[:20])


def test_measures_a_server_with_and_without_the_effect(monkeypatch):
    monkeypatch.setattr(probe, "REPEATS", 3)

    async def run(slow):
        async with serve(probe.stand_in(slow)) as base:
            return probe.score(await probe.measure(base, "stand-in"))["slowdown"]
    assert min(asyncio.run(run(True)).values()) > 1.7 > 1.4 > max(asyncio.run(run(False)).values())


def test_document_quotes_the_predictions(capsys):
    probe.main(["--plan"])
    assert capsys.readouterr().out in (ROOT / "docs/evidence/align_probe_prereg.md").read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "linux", reason="DGX launcher uses Linux tools")
@pytest.mark.parametrize(("manifest", "gpu", "message"), [
    (None, "0, 0", "goes first"), ('{"status": "INCOMPLETE"}', "0, 0", "goes first"),
    ('{"status": "COMPLETE"}', "16000, 0", "the GPU is in use")])
def test_launcher_never_gets_ahead_of_j7_or_another_user(tmp_path, manifest, gpu, message):
    for name, body in {"vllm": "touch $HOME/started", "nvidia-smi": f"echo '{gpu}'", "pgrep": "exit 1", "git": "exit 0"}.items():
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)
    if manifest:
        sweep = tmp_path / "sweeps/j7-abc"
        sweep.mkdir(parents=True)
        (sweep / "f1_grid_manifest.json").write_text(manifest)
    result = subprocess.run(["bash", str(ROOT / "scripts/align_probe.sh")], capture_output=True, text=True, timeout=20,
                            env={**os.environ, "HOME": str(tmp_path), "PATH": f"{tmp_path}/bin:/usr/bin:/bin", "SAMPLE_S": "0"})
    assert result.returncode == 1 and message in result.stderr
    assert not (tmp_path / "started").exists() and not list(tmp_path.glob("sweeps/align-*"))


@pytest.mark.skipif(sys.platform != "linux", reason="DGX launcher uses Linux tools")
def test_whole_launch_against_a_fake_vllm(tmp_path):
    clone = tmp_path / "clone"
    for folder in ("scripts", "b200"):
        (clone / folder).mkdir(parents=True)
    shutil.copy(ROOT / "scripts/align_probe.sh", clone / "scripts")
    (clone / "scripts/align_probe.py").write_text(
        f"import sys\nsys.path.insert(0, {str(ROOT)!r})\nfrom scripts.align_probe import main\nraise SystemExit(main())\n")
    (clone / "b200/full_sweep.sh").write_text(f"""
[[ $MODEL == Qwen/Qwen3-32B-FP8 && $QUEUE_SERVER_ONLY == 1 && $CUDA_VISIBLE_DEVICES == 0 ]] || exit 1
mkdir -p "$OUT"
cd {ROOT} && exec python3 -c '
import asyncio, os
from pathlib import Path
from scripts.align_probe import stand_in
from stress.mock_vllm import serve
async def run():
    async with serve(stand_in()) as base:
        Path(os.environ["OUT"], "queue-server.ready").write_text(base + "\\n")
        Path(os.environ["HOME"], "server.pid").write_text(str(os.getpid()))
        await asyncio.sleep(120)
asyncio.run(run())'
""")
    for name, body in {"vllm": "exit 0", "nvidia-smi": "echo '0, 0'", "pgrep": "exit 1",
                       "git": "[[ $1 == status ]] || echo abc1234"}.items():
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)
    j7 = tmp_path / "sweeps/j7-abc"
    j7.mkdir(parents=True)
    (j7 / "f1_grid_manifest.json").write_text('{"status": "COMPLETE"}')
    env = {**os.environ, "HOME": str(tmp_path), "SAMPLE_S": "0",
           "PATH": f"{tmp_path}/bin:{Path(sys.executable).parent}:/usr/bin:/bin"}

    def launch():
        return subprocess.run(["bash", str(clone / "scripts/align_probe.sh")], capture_output=True, text=True, timeout=90, env=env)
    first = launch()
    assert first.returncode == 0, first.stderr
    assert json.loads((tmp_path / "sweeps/align-abc1234/align_probe.json").read_text())["verdict"] == "CONFIRMED"
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "server.pid").read_text()), 0)
    again = launch()
    assert again.returncode == 1 and "scored once" in again.stderr
