import os
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize(("selector", "expected"), [("0", "0"), ("GPU-efbe73dd-1234", "7")])
@pytest.mark.parametrize("stays_busy", [False, True])
def test_full_sweep_exports_a_numeric_cuda_device(selector, expected, stays_busy):
    if os.name == "nt":
        git = shutil.which("git")
        bash = Path(git).parents[1] / "bin" / "bash.exe" if git else None
        if bash is not None and not bash.is_file():
            bash = None
    else:
        bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Bash is required to test the shell preflight")

    script = Path(__file__).resolve().parents[1] / "b200" / "full_sweep.sh"
    # Intercept nvidia-smi and stop at the first mkdir, before any files or
    # processes are created. A child Bash confirms the value was exported.
    harness = """
    slept=0
    sleep() { slept=$((slept + $1)); SECONDS=$((SECONDS + $1)); }
    nvidia-smi() {
      used=2049
      if (( slept >= 5 && STAYS_BUSY == 0 )); then used=2048; fi
      echo "7, GPU-efbe73dd-1234, $used"
    }
    mkdir() { "$BASH" -c 'printf "%s\\n" "$CUDA_VISIBLE_DEVICES"'; exit; }
    source "$0"
    """
    completed = subprocess.run([str(bash), "-c", harness, script.as_posix()],
                               env=dict(os.environ, CUDA_VISIBLE_DEVICES=selector, FORCE="0",
                                        STAYS_BUSY=str(int(stays_busy))),
                               capture_output=True, text=True, timeout=15)
    assert "waiting for release" in completed.stderr
    if stays_busy:
        assert completed.returncode == 1 and "after 120 s" in completed.stderr
        assert not completed.stdout
        return
    assert completed.returncode == 0
    assert completed.stdout.strip() == expected
    assert completed.stdout.strip().isdigit()
