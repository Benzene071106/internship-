import os
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize(("used", "passed"), [(40000, True), (40001, False)])
def test_functional_full_sweep_gate(used, passed):
    bash = require_bash()
    script = Path(__file__).resolve().parents[1] / "b200/full_sweep.sh"
    harness = """
    git() { echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa; }
    timeout() { shift; "$@"; }
    nvidia-smi() { echo "0, GPU-a0, $TEST_USED, 180000"; }
    sleep() { :; }
    mkdir() { echo "gate passed"; exit; }
    unset DRY_GPU_MEMORY_LIMIT_MIB
    source "$0"
    """
    result = subprocess.run([str(bash), "-c", harness, script.as_posix()],
                            env=dict(os.environ, FUNCTIONAL="1", FORCE="0", DRY_RUN="0",
                                     FUNC_MIN_FREE_MIB="140000", FUNC_GPU_UTIL="0.55", QUEUE_SERVER_ONLY="1",
                                     CUDA_VISIBLE_DEVICES="0", OUT="/test/functional-test/server/start-1",
                                     TEST_USED=str(used)), capture_output=True, text=True, timeout=15)
    assert (result.returncode == 0) is passed
    assert ("gate passed" in result.stdout) is passed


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

@pytest.mark.parametrize(("dry_run", "limit"), [(None, 2048), ("0", 2048), ("1", 4096), ("shared", 15724)])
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
    if dry_run == "shared":
        env["SHARED_BASELINE_MIB"] = "15324"
    elif dry_run is not None:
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
        assert result.stdout.count("warmup (30 s discarded) direct_1 gateway_1 direct_2 gateway_2") == len(expected)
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


@pytest.mark.parametrize("control", [None, "aa", "delay10", "none"])
def test_acceptance_shell_runs_one_matching_warmup_before_abab(tmp_path, control):
    script = Path(__file__).resolve().parents[1] / "b200" / "gateway_acceptance.sh"
    # Exercise the actual arm loop without launching a server or making requests.
    harness = r"""
    set -euo pipefail
    HERE="$(dirname "$1")"
    BASE=http://fixture:8000
    VPID=1
    GPU_INDEX=0
    MODEL=fixture
    server_log=fixture.log
    commit=fixture
    fail() { echo "$*" >&2; exit 1; }
    log() { :; }
    verify_identity() { :; }
    kill() { :; }
    source "$1"
    start_acceptance_gateway() { gateway_pid=1; }
    start_arm_gpu_samples() { printf '%s %s\n' "$1" "$2" >> "$OUT/gpu-calls"; }
    python3() {
      if [[ $1 == -c || $2 == bench.b200_gateway_results ]]; then return 0; fi
      [[ $1 == -m && $2 == b200.loadtest ]] || exit 99
      shift 2
      while (( $# > 0 )); do
        case $1 in
          --out) arm=$(basename "$2" .csv);;
          --base) endpoint=$2;;
          --rate) rate=$2;;
          --prompt-len) prompt=$2;;
          --max-tokens) output=$2;;
          --duration) duration=$2;;
          --warmup) prelude=$2;;
          --seed) seed=$2;;
        esac
        shift
      done
      printf '%s %s %s %s %s %s %s %s\n' "$arm" "$endpoint" "$rate" "$prompt" "$output" \
        "$duration" "$prelude" "$seed" >> "$OUT/calls"
    }
    run_gateway_acceptance
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GATEWAY_ACCEPTANCE_")}
    env.update(OUT=tmp_path.as_posix(), CONTROL=control or "none", DRY_RUN="0")
    if control is not None:
        env.update(GATEWAY_ACCEPTANCE_RATE="10", GATEWAY_ACCEPTANCE_DURATION="60",
                   GATEWAY_ACCEPTANCE_WARMUP="15")
    result = subprocess.run([str(require_bash()), "-c", harness, "fixture", script.as_posix()],
                            env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert len((tmp_path / "gpu-calls").read_text().splitlines()) == (9 if control is None else 5)
    rates = (10, 20) if control is None else (10,)
    duration, prelude = (120, 30) if control is None else (60, 15)
    order = ("warmup", "direct_1", "gateway_1", "direct_2", "gateway_2")
    expected = []
    for rate in rates:
        for arm in (order if rate == rates[0] else order[1:]):
            endpoint = ("http://127.0.0.1:8001" if control != "aa" and arm.startswith("gateway_")
                        else "http://fixture:8000")
            seed = 41 if arm == "warmup" else 7
            timing = "30 1" if arm == "warmup" else f"{duration} {prelude}"
            expected.append(f"{rate}-{arm} {endpoint} {rate} 256 64 {timing} {seed}")
    assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines() == expected


def test_gateway_salts_isolate_control_rate_arm_warmup_and_run_directory():
    script = Path(__file__).resolve().parents[1] / "b200" / "gateway_acceptance.sh"
    harness = """
    source "$1"
    for OUT in /first /retry; do
      for CONTROL in aa delay10 none; do
        for rate in 10 20; do
          for arm in warmup direct_1 gateway_1 direct_2 gateway_2; do
            arm_cache_salt "$rate" "$arm"
            echo
          done
        done
      done
    done
    """
    result = subprocess.run([str(require_bash()), "-c", harness, "test", script.as_posix()],
                            check=True, capture_output=True, text=True, timeout=15)
    salts = result.stdout.splitlines()
    assert len(salts) == len(set(salts)) == 60
    assert "gateway-aa-10-warmup:/first" in salts


@pytest.mark.parametrize(("dry_run", "limit", "used", "passes"), [
    ("1", "24576", 18930, True),     # idle co-tenant memory within the explicit dry-run limit
    ("1", "24576", 24577, False),    # still enforced
    ("1", "24577", 100, False),      # cap
    ("1", "4095", 100, False),       # not a tightening knob
    ("1", "abc", 100, False),
    ("0", "24576", 100, False),      # never for a real run
    (None, "24576", 100, False),
])
def test_full_sweep_dry_memory_override_is_dry_only_and_capped(dry_run, limit, used, passes):
    script = Path(__file__).resolve().parents[1] / "b200" / "full_sweep.sh"
    harness = """
    nvidia-smi() { printf "0, GPU-efbe73dd-1234, %s\\n" "$MOCK_USED"; }
    sleep() { SECONDS=$((SECONDS + 121)); }
    mkdir() { echo "preflight passed"; exit 0; }
    source "$0"
    """
    env = dict(os.environ, CUDA_VISIBLE_DEVICES="0", MOCK_USED=str(used), DRY_GPU_MEMORY_LIMIT_MIB=limit)
    env.pop("FORCE", None)
    env.pop("DRY_RUN", None)
    if dry_run is not None:
        env["DRY_RUN"] = dry_run
    completed = subprocess.run([str(require_bash()), "-c", harness, script.as_posix()],
                               env=env, capture_output=True, text=True, timeout=15)
    assert (completed.returncode == 0) is passes, completed.stderr
    if passes:
        assert "memory limit RAISED to 24576 MiB" in completed.stderr
