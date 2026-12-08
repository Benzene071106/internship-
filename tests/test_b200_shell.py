import os
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize(("selector", "expected"), [("0", "0"), ("GPU-efbe73dd-1234", "7")])
def test_full_sweep_exports_a_numeric_cuda_device(selector, expected):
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
    nvidia-smi() { printf '7, GPU-efbe73dd-1234, 0\\n'; }
    mkdir() { "$BASH" -c 'printf "%s\\n" "$CUDA_VISIBLE_DEVICES"'; exit; }
    source "$0"
    """
    completed = subprocess.run([str(bash), "-c", harness, script.as_posix()],
                               env=dict(os.environ, CUDA_VISIBLE_DEVICES=selector),
                               capture_output=True, text=True, timeout=15, check=True)
    assert completed.stdout.strip() == expected
    assert completed.stdout.strip().isdigit()
