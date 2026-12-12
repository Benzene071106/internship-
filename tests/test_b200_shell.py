import os
from pathlib import Path
import shutil
import subprocess

import pytest


def require_bash():
    if os.name == "nt":
        git = shutil.which("git")
        bash = Path(git).parents[1] / "bin" / "bash.exe" if git else None
        if bash is not None and not bash.is_file():
            bash = None
    else:
        bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Bash is required to test the shell preflight")
    return bash


@pytest.mark.parametrize(("selector", "expected"), [("0", "0"), ("GPU-efbe73dd-1234", "7")])
@pytest.mark.parametrize("stays_busy", [False, True])
def test_full_sweep_exports_a_numeric_cuda_device(selector, expected, stays_busy):
    bash = require_bash()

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

@pytest.mark.parametrize(("dry_run", "limit"), [(None, 2048), ("0", 2048), ("1", 4096)])
@pytest.mark.parametrize("over_limit", [False, True])
def test_full_sweep_applies_dry_run_memory_limit(dry_run, limit, over_limit):
    script = Path(__file__).resolve().parents[1] / "b200" / "full_sweep.sh"
    # Exercise the real preflight with a fake GPU and a fast-forwarded timeout.
    # Stop at mkdir on success, before a workload or server can start.
    harness = """
    nvidia-smi() { printf "0, GPU-efbe73dd-1234, %s\\n" "$MOCK_USED"; }
    sleep() { SECONDS=$((SECONDS + 121)); }
    mkdir() { echo "preflight passed"; exit 0; }
    source "$0"
    """
    used = limit + int(over_limit)
    env = dict(os.environ, CUDA_VISIBLE_DEVICES="0", MOCK_USED=str(used))
    env.pop("FORCE", None)
    env.pop("DRY_RUN", None)
    if dry_run is not None:
        env["DRY_RUN"] = dry_run

    completed = subprocess.run([str(require_bash()), "-c", harness, script.as_posix()],
                               env=env, capture_output=True, text=True, timeout=15)

    warning = "DRY RUN: relaxed GPU memory limit 4096 MiB (co-tenant allowed, measurements not valid)"
    assert completed.stderr.splitlines().count(warning) == int(dry_run == "1")
    if over_limit:
        assert completed.returncode == 1
        assert not completed.stdout
        assert f"GPU still has {used} MiB in use after 120 s (limit: {limit} MiB)." in completed.stderr
    else:
        assert completed.returncode == 0
        assert completed.stdout.strip() == "preflight passed"
        assert "waiting for release" not in completed.stderr


@pytest.mark.parametrize(("control", "expected"), [(None, ("aa", "delay10", "none")),
                                                  ("delay10", ("delay10",)),
                                                  ("none", ("none",)), ("bad", ())])
def test_controls_plan(tmp_path, control, expected):
    bash = require_bash()
    script = Path(__file__).resolve().parents[1] / "b200/gateway_controls.sh"
    out = tmp_path / "unused"
    env = dict(os.environ, OUT=str(out), DRY_RUN="1")
    for key in ("CONTROL", "CONTROL_DURATION", "CONTROL_WARMUP"):
        env.pop(key, None)
    if control is not None:
        env["CONTROL"] = control
    result = subprocess.run([str(bash), script.as_posix(), "--plan"], env=env,
                            capture_output=True, text=True, timeout=15)
    assert not out.exists()
    if expected:
        assert result.returncode == 0
        assert [line.split()[0] for line in result.stdout.splitlines()] == [f"CONTROL={c}" for c in expected]
        assert result.stdout.count("30 s measurement + 1 s warmup") == len(expected)
    else:
        assert result.returncode == 2
        assert "Invalid CONTROL" in result.stderr


@pytest.mark.parametrize(("override", "duration", "warmup"), [(False, 60, 15), (True, 120, 30)])
def test_controls_plan_duration(tmp_path, override, duration, warmup):
    script = Path(__file__).resolve().parents[1] / "b200/gateway_controls.sh"
    out = tmp_path / "unused"
    env = dict(os.environ, OUT=str(out), DRY_RUN="0", CONTROL="aa")
    env.pop("CONTROL_DURATION", None)
    env.pop("CONTROL_WARMUP", None)
    if override:
        env.update(CONTROL_DURATION=str(duration), CONTROL_WARMUP=str(warmup))
    result = subprocess.run([str(require_bash()), script.as_posix(), "--plan"], env=env,
                            capture_output=True, text=True, timeout=15, check=True)
    assert f"{duration} s measurement + {warmup} s warmup per arm" in result.stdout
    assert not out.exists()
