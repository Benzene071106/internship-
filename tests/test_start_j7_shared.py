import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(sys.platform != "linux", reason="a launcher for the GPU host")
@pytest.mark.parametrize("readings, watcher, starts", [
    (["15324, 0"] * 3, False, True), (["15324, 0", "15324, 60", "15324, 0", "16000, 0"] + ["15324, 0"] * 3, False, True),
    (["936, 0"] * 9, False, False), (["15324, 0"] * 3, True, False)])
def test_j7_starts_only_after_a_quiet_stretch_and_without_the_old_watcher(tmp_path, readings, watcher, starts):
    clone, tools = tmp_path / "clone/scripts", tmp_path / "bin"
    clone.mkdir(parents=True)
    tools.mkdir()
    shutil.copy(ROOT / "scripts/start_j7_shared.sh", clone)
    (tmp_path / "readings").write_text("\n".join(readings) + "\n")
    commands = {"nvidia-smi": 'line=$(head -1 "$HOME/readings"); sed -i 1d "$HOME/readings"; [[ -n $line ]] && echo "$line"', "git": "echo abc1234", "vllm": ":",
                "pgrep": "echo 7 queue_j7.sh" if watcher else "exit 1", "python3": 'echo "$SHARED_BASELINE_MIB $*" > "$HOME/started"'}
    for name, text in commands.items():
        (tools / name).write_text("#!/bin/bash\n" + text + "\n")
        (tools / name).chmod(0o755)
    result = subprocess.run(["bash", clone / "start_j7_shared.sh"], capture_output=True, text=True, timeout=30,
                            env={**os.environ, "HOME": str(tmp_path), "PATH": f"{tools}:{os.environ['PATH']}", "QUIET_SAMPLES": "3", "SAMPLE_S": "0"})
    assert (result.returncode == 0) == starts == (tmp_path / "started").exists(), result.stdout
    if starts:
        assert not (tmp_path / "readings").read_text().strip()
        assert (tmp_path / "started").read_text().startswith("15324 -m b200.f1_clean_sweep --tier F ")
