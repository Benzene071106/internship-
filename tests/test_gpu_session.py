"""Exercise the runbook without a GPU, network, Git repository, or tmux server."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/gpu_session.sh"
COMMIT = "23e6b22" + "a" * 33
ORIGIN = "https://github.com/Benzene071106/internship-"
GIT_BASH = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
BASH = str(GIT_BASH) if sys.platform == "win32" and GIT_BASH.is_file() else shutil.which("bash")
pytestmark = pytest.mark.skipif(not BASH, reason="Bash is unavailable")


def executable(path, contents):
    path.write_text("#!/usr/bin/env bash\nset -eu\n" + contents, encoding="utf-8", newline="\n")
    path.chmod(0o755)


@pytest.fixture
def session(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    ops = tmp_path / "venvs/ops/bin"
    ops.mkdir(parents=True)
    calls = tmp_path / "calls"
    executable(fake / "git", r'''
printf 'git %s\n' "$*" >> "$HOME/calls"
case "$*" in
  'init --bare '*) mkdir -p "$3" ;;
  *'remote add origin '*) ;;
  *'remote get-url origin') echo "$TEST_ORIGIN" ;;
  *' fetch '*) [[ ${TEST_FETCH_FAIL:-0} == 0 ]] ;;
  *' rev-parse --verify '*) echo "$TEST_COMMIT" ;;
  *'worktree add --detach '*) mkdir -p "$5" ;;
  *' rev-parse --show-toplevel') echo "$2" ;;
  *' rev-parse --path-format=absolute --git-common-dir') echo "$HOME/runs/gpu-session.git" ;;
  *' rev-parse HEAD') echo "$TEST_COMMIT" ;;
  *' rev-parse --abbrev-ref HEAD') echo HEAD ;;
  *' status --porcelain '*) if [[ ${TEST_DIRTY:-0} == 1 ]]; then echo ' M source'; fi ;;
  *' show refs/remotes/origin/main:scripts/run_report.py')
    echo 'import sys; print("report", *sys.argv[1:])' ;;
  *) echo "Unexpected git command: $*" >&2; exit 99 ;;
esac
''')
    executable(fake / "nvidia-smi", r'''
printf 'gpu %s\n' "$*" >> "$HOME/calls"
if [[ -n ${TEST_GPU_SERIES:-} ]]; then
    count=$(grep -c '^gpu ' "$HOME/calls")
    IFS=';' read -r -a series <<< "$TEST_GPU_SERIES"
    echo "${series[count-1]}"
else
    echo "${TEST_GPU:-0, GPU-a0, 2, 0}"
fi
''')
    executable(fake / "tmux", r'''
if [[ $1 == -S ]]; then
    [[ $2 == "$HOME/runs/gpu-session.tmux" ]]
    shift 2
fi
printf 'tmux %s\n' "$1" >> "$HOME/calls"
if [[ $1 == list-sessions ]]; then
    printf '%s\n' "${TEST_SESSIONS:-}"
    exit
fi
shift
while [[ $1 == -* ]]; do
    case "$1" in
      -d) shift ;;
      -s) printf 'session=%s\n' "$2" >> "$HOME/calls"; shift 2 ;;
      -c) cd "$2"; shift 2 ;;
      -e) export "$2"; shift 2 ;;
      *) exit 99 ;;
    esac
done
"$@" || true
''')
    executable(fake / "curl", r'''
printf 'curl %s\n' "$*" >> "$HOME/calls"
[[ ${TEST_GATEWAY:-1} == 1 ]] || exit 22
printf '# HELP gateway_requests_total Requests\n'
''')
    executable(fake / "sleep", 'if [[ $1 == 2 ]]; then command -p sleep 0.05; fi\n')
    executable(fake / "flock", '[[ "$*" == "-n 9" ]]\n')
    executable(ops / "python", r'''
printf 'python dry=%s force=%s %s\n' "${DRY_RUN:-}" "${FORCE:-}" "$*" >> "$HOME/calls"
printf 'dry-limit=%s\n' "${DRY_GPU_MEMORY_LIMIT_MIB:-}" >> "$HOME/calls"
if [[ $1 == - ]]; then exec "$TEST_PYTHON" "$@"; fi
if [[ ${3:-} == --plan ]]; then printf 'mock plan dry=%s\n' "$DRY_RUN"; exit; fi
printf '%s\n' "${TEST_CHILD_LOG:-mock child}"
exit "${TEST_CHILD_EXIT:-0}"
''')

    def run(*args, **overrides):
        env = os.environ | {
            "TEST_HOME": str(tmp_path), "TEST_SCRIPT": str(SCRIPT), "TEST_PYTHON": sys.executable,
            "TEST_COMMIT": COMMIT, "TEST_ORIGIN": ORIGIN, "FORCE": "0", "GPU_INDEX": "0",
        } | overrides
        return subprocess.run(
            [BASH, "-c", '''
            if command -v cygpath >/dev/null; then
                TEST_HOME=$(cygpath -u "$TEST_HOME")
                TEST_SCRIPT=$(cygpath -u "$TEST_SCRIPT")
                if [[ $1 == report ]]; then set -- "$1" "$(cygpath -u "$2")"; fi
            fi
            export HOME="$TEST_HOME" PATH="$TEST_HOME/bin:$PATH"
            exec bash "$TEST_SCRIPT" "$@"
            ''', "p24", *map(str, args)],
            env=env, text=True, encoding="utf-8", capture_output=True, timeout=25,
        )

    return run, calls


def test_functional_launch_checks_three_samples_and_never_publishes(session, tmp_path):
    run, calls = session
    executable(tmp_path / "bin/date", 'if [[ $* == +%H%M ]]; then echo 1659; else command -p date "$@"; fi\n')
    ok(run("prep", COMMIT))
    ops = tmp_path / "venvs/ops/bin/python"
    script = ops.read_text(encoding="utf-8").splitlines(keepends=True)
    script.insert(-1, 'printf "publish=%s functional=%s\\n" "$OPS_PUBLISH" "$FUNCTIONAL" >> "$HOME/calls"\n')
    ops.write_text("".join(script), encoding="utf-8", newline="\n")
    # The second sample is one MiB below the minimum; the final launch is exactly at it.
    result = run("functional", COMMIT, FUNC_MIN_FREE_MIB="60000", OPS_PUBLISH="1",
                 TEST_GPU_SERIES="0,GPU-a0,120000,180000;0,GPU-a0,120001,180000")
    assert result.returncode != 0 and "60000 MiB free" in result.stderr + result.stdout
    assert "new-session" not in calls.read_text()
    calls.write_text("", encoding="utf-8")
    text = ok(run("functional", COMMIT, FUNC_MIN_FREE_MIB="60000", FUNC_GPU_UTIL="0.30",
                  FUNC_MAX_MINUTES="120", OPS_PUBLISH="1", TEST_GPU="0,GPU-a0,120000,180000"))
    assert "functional-23e6b22" in text and "/sweeps/functional-" in text
    log = calls.read_text()
    assert "publish=0 functional=1" in log
    assert log.count("--query-gpu=index,uuid,memory.used,memory.total") == 3
    assert "DRY_RUN=1" not in log
    assert "SESSION_EXIT" in next((tmp_path / "runs").glob("functional-*.log")).read_text()


def test_functional_clock_and_session_interlock(session, tmp_path):
    run, calls = session
    executable(tmp_path / "bin/date",
               'if [[ $* == +%H%M ]]; then echo "$TEST_IST_CLOCK"; else command -p date "$@"; fi\n')
    ok(run("prep", COMMIT))
    assert "close at 17:00" in run("functional", COMMIT, TEST_IST_CLOCK="1700").stderr
    assert "incompatible" in run("functional", COMMIT, DRY_RUN="1", TEST_IST_CLOCK="1659").stderr
    for mode in ("dry", "real", "f1", "functional"):
        result = run("functional", COMMIT, TEST_IST_CLOCK="1659", TEST_SESSIONS=f"{mode}-abcdef0")
        assert "already active" in result.stderr
    completed_manifest(tmp_path / "sweeps/night-23e6b22-dry-run")
    (tmp_path / "runs/dry-23e6b22.log").write_text(f"\nSESSION_EXIT {COMMIT} 0\n", encoding="utf-8")
    for mode in ("dry", "real", "f1"):
        result = run(mode, COMMIT, TEST_SESSIONS="functional-abcdef0", F1_MAX_SEQS="1", F1_ALLOCATION="test")
        assert "already active" in result.stderr
    assert "new-session" not in calls.read_text()


def completed_manifest(folder, commit=COMMIT, *, current=None):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "queue_manifest.json").write_text(json.dumps({
        "settings": {"commit": commit, "dry_run": True},
        "current": current or {}, "job_order": ["gateway"],
        "jobs": {"gateway": {"status": "failed", "reason": "comparison verdict"}},
    }), encoding="utf-8")


def ok(result):
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_status_is_read_only(session, tmp_path):
    run, calls = session
    out = tmp_path / "sweeps/night-fixture"
    out.mkdir(parents=True)
    (out / "STATUS.md").write_text("queue status", encoding="utf-8")
    stdout = ok(run("status", TEST_SESSIONS="some-session"))
    assert "queue status" in stdout and "some-session" in stdout
    assert sum(line.startswith("gpu ") for line in calls.read_text().splitlines()) == 3
    assert not (tmp_path / "runs").exists()


def test_prep_checks_hash_tree_and_prints_both_plans(session, tmp_path):
    run, calls = session
    stdout = ok(run("prep", COMMIT[:7]))
    assert "mock plan dry=1" in stdout and "mock plan dry=0" in stdout
    assert (tmp_path / f"run-{COMMIT[:7]}").is_dir()
    assert "worktree add --detach" in calls.read_text()
    assert "differs" in run("prep", "1234567").stderr
    assert "dirty" in run("prep", COMMIT, TEST_DIRTY="1").stderr
    assert "origin" in run("prep", COMMIT, TEST_ORIGIN="https://example.org").stderr
    assert run("prep", COMMIT, TEST_FETCH_FAIL="1").returncode != 0


def test_launch_dry_and_real_with_matching_finished_dry_run(session, tmp_path):
    run, calls = session
    short = COMMIT[:7]
    ok(run("prep", short))
    assert run("real", short).returncode != 0
    assert run("dry", short, FORCE="1").returncode != 0
    assert run("dry", short, TEST_GPU="0, GPU-a0, 4097, 0").returncode != 0
    assert run("dry", short, TEST_GPU_SERIES="0,GPU-a0,0,0;0,GPU-a0,0,10").returncode != 0
    assert run("dry", short, TEST_SESSIONS="f1-1234567").returncode != 0
    assert "new-session" not in calls.read_text()
    ok(run("dry", short, TEST_GPU="0, GPU-a0, 4096, 9", TEST_CHILD_EXIT="1"))
    assert run("dry", short).returncode != 0
    dry = tmp_path / f"sweeps/night-{short}-dry-run"
    completed_manifest(dry, "0" * 40)
    assert "does not match" in run("real", short).stderr
    completed_manifest(dry, current={"job": "gateway"})
    assert "has not finished" in run("real", short).stderr
    completed_manifest(dry)
    fault = dry / "server.log"
    for message in ("Traceback (most recent call last)", "missing dependency: pandas", "Address already in use"):
        fault.write_text(message, encoding="utf-8")
        assert "execution blocker" in run("real", short).stderr
    fault.write_text("server ready", encoding="utf-8")
    ok(run("real", COMMIT))
    messages = calls.read_text()
    assert f"session=dry-{short}" in messages and f"session=real-{short}" in messages
    assert "python dry=1 force= -m b200.night_queue" in messages
    assert "python dry=0 force= -m b200.night_queue" in messages
    log = (tmp_path / "runs/DGX_LOG.md").read_text()
    assert f"launch real {COMMIT}" in log and f"exit dry {COMMIT} rc=1" in log


def test_f1_keeps_strict_gate_and_allocation(session, tmp_path):
    run, calls = session
    short = COMMIT[:7]
    ok(run("prep", short))
    ok(run("dry", short))
    completed_manifest(tmp_path / f"sweeps/night-{short}-dry-run")
    assert "F1_MAX_SEQS" in run("f1", short).stderr
    options = {"F1_MAX_SEQS": "1990", "F1_ALLOCATION": "approved slot"}
    assert "GPU gate failed" in run("f1", short, TEST_GPU="0,GPU-a0,955,1", **options).stderr
    ok(run("f1", short, TEST_GPU="0,GPU-a0,954,4", **options))
    assert f"session=f1-{short}" in calls.read_text()
    assert "--tier A --gpu-index 0 --port 8000 --max-seqs 1990 --allocation approved slot" in calls.read_text()


def test_live_and_report(session, tmp_path):
    run, calls = session
    short = COMMIT[:7]
    ok(run("prep", short))
    assert "Gateway metrics" in run("live", short, "--frames", 2, TEST_GATEWAY="0").stderr
    assert "positive" in run("live", short, "--frames", 0).stderr
    stdout = ok(run("live", short, "--frames", 2))
    assert "metrics.jsonl" in stdout
    assert "--gateway http://127.0.0.1:8001 --vllm http://127.0.0.1:8000 --frames 2" in calls.read_text()
    assert calls.read_text().count(" fetch ") == 1
    out = tmp_path / "sweeps/night-report"
    completed_manifest(out, current={"job": "gateway"})
    assert run("report", out).returncode != 0
    completed_manifest(out)
    stdout = ok(run("report", out))
    assert "night-report" in stdout and "reports" in stdout and "DGX_LOG.md" in stdout
    assert run("report", tmp_path).returncode != 0


def test_dry_memory_override_raises_memory_gate_only_for_dry(session, tmp_path):
    run, calls = session
    short = COMMIT[:7]
    ok(run("prep", short))
    busy = "0, GPU-a0, 18930, 0"
    assert "GPU gate failed" in run("dry", short, TEST_GPU=busy).stderr
    assert "4096 to 24576" in run("dry", short, TEST_GPU=busy, DRY_GPU_MEMORY_LIMIT_MIB="99999").stderr
    assert "4096 to 24576" in run("dry", short, TEST_GPU=busy, DRY_GPU_MEMORY_LIMIT_MIB="1000").stderr
    assert "GPU gate failed" in run("dry", short, TEST_GPU="0, GPU-a0, 18930, 30",
                                    DRY_GPU_MEMORY_LIMIT_MIB="24576").stderr
    assert "GPU gate failed" in run("dry", short, TEST_GPU="0, GPU-a0, 4000, 30").stderr
    assert "only valid for the dry command" in run("real", short, DRY_GPU_MEMORY_LIMIT_MIB="24576").stderr
    assert "new-session" not in calls.read_text()
    stdout = ok(run("dry", short, TEST_GPU=busy, DRY_GPU_MEMORY_LIMIT_MIB="24576"))
    assert "dry-run memory gate raised to 24576 MiB" in stdout
    assert f"session=dry-{short}" in calls.read_text()
    assert "dry-limit=24576" in calls.read_text()  # reaches the queue's environment


def test_real_gate_allows_29_percent_and_blocks_30(session):
    run, calls = session
    short = COMMIT[:7]
    ok(run("prep", short))
    assert "utilization < 30%" in run("dry", short, TEST_GPU="0, GPU-a0, 4000, 30").stderr
    ok(run("dry", short, TEST_GPU="0, GPU-a0, 4000, 29"))
    assert "session=dry-" in calls.read_text()
