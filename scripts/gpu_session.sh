#!/usr/bin/env bash
set -euo pipefail

home=$(realpath -e -- "$HOME")
runs=$home/runs
sweeps=$home/sweeps
repo=$runs/gpu-session.git
dgx_log=$runs/DGX_LOG.md
socket=$runs/gpu-session.tmux
ops=$home/venvs/ops/bin
origin=https://github.com/Benzene071106/internship-
gpu_index=${GPU_INDEX:-0}

fail() { printf '%s\n' "$*" >&2; exit 1; }
usage() {
    printf '%s\n' 'gpu_session.sh status | prep HASH | dry HASH | real HASH | f1 HASH | functional HASH | live HASH --frames N | report DIR'
}

git_session() { git --git-dir="$repo" "$@"; }
tmux_session() { tmux -S "$socket" "$@"; }

gpu_samples() {
    local min_free=${3:-} query=index,uuid,memory.used,utilization.gpu
    if [[ -n $min_free ]]; then query=index,uuid,memory.used,memory.total; fi
    local max_memory=${1:-} max_util=${2:-} sample index uuid identity='' memory util i
    [[ $gpu_index =~ ^(0|[1-9][0-9]*)$ ]] || fail 'GPU_INDEX must be an integer index'
    for i in 1 2 3; do
        sample=$(timeout 5 nvidia-smi -i "$gpu_index" --query-gpu="$query" \
            --format=csv,noheader,nounits) || fail 'GPU query failed'
        printf 'GPU sample %s/3: %s\n' "$i" "$sample"
        sample=${sample//[[:space:]]/}
        [[ $sample =~ ^([0-9]+),(GPU-[[:xdigit:]-]+),([0-9]+),([0-9]+)$ ]] || fail 'Malformed GPU sample'
        index=${BASH_REMATCH[1]} uuid=${BASH_REMATCH[2]}
        memory=$((10#${BASH_REMATCH[3]})) util=$((10#${BASH_REMATCH[4]}))
        if [[ $index != "$gpu_index" || ( -n $identity && $identity != "$uuid" ) ]]; then
            fail 'Unexpected GPU identity or utilization'
        fi
        identity=$uuid
        if [[ -n $min_free ]]; then
            (( util >= memory && util - memory >= min_free )) ||
                fail "GPU gate failed: require at least $min_free MiB free"
        elif (( util > 100 )); then
            fail 'Unexpected GPU identity or utilization'
        elif [[ -n $max_memory ]] && (( memory > max_memory || util >= max_util )); then
            fail "GPU gate failed: require memory <= $max_memory MiB and utilization < $max_util%"
        fi
        if (( i < 3 )); then sleep 5; fi
    done
}

status() {
    local data rc=0
    printf '%s\n' 'Default tmux sessions'
    if ! tmux list-sessions 2>/dev/null; then printf '%s\n' 'None'; fi
    printf '%s\n' 'GPU runbook tmux sessions'
    if ! tmux_session list-sessions 2>/dev/null; then printf '%s\n' 'None'; fi
    (gpu_samples) || rc=$?
    if [[ -f $dgx_log ]]; then tail -n 5 -- "$dgx_log"; fi
    for data in "$sweeps"/night-*/STATUS.md "$sweeps"/functional-*/STATUS.md; do
        [[ -f $data ]] || continue
        printf '\n%s\n' "$data"
        cat -- "$data"
    done
    return "$rc"
}

inside() {
    [[ $(realpath -m -- "$1") == "$1" ]] || fail "Unexpected symlink or path: $1"
}

environment() {
    [[ ${FORCE:-0} != 1 ]] || fail 'Unset FORCE before using this runbook'
    [[ -x $ops/python ]] || fail "Missing Ops Python: $ops/python"
    export PATH="$ops:$PATH" PIP_USER=0 PYTHONDONTWRITEBYTECODE=1
    export GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=Never
    export TMPDIR="$runs/tmp" XDG_CACHE_HOME="$runs/cache" MPLCONFIGDIR="$runs/cache/matplotlib"
    export HF_HUB_CACHE="$home/hf/hub" HF_HOME="$runs/cache/hf" HF_HUB_OFFLINE=1
    export VLLM_CACHE_ROOT="$runs/cache/vllm" VLLM_CONFIG_ROOT="$runs/config/vllm"
    export TRITON_CACHE_DIR="$runs/cache/triton" CUDA_CACHE_PATH="$runs/cache/cuda"
    export TORCHINDUCTOR_CACHE_DIR="$runs/cache/torchinductor"
    export CUDA_VISIBLE_DEVICES="$gpu_index" PORT=8000 GPU_INDEX="$gpu_index"
    unset FORCE
}

refresh_main() {
    [[ $(git_session remote get-url origin) == "$origin" ]] || fail 'Unexpected session Git origin'
    timeout 30 git --git-dir="$repo" fetch --no-tags origin \
        '+refs/heads/main:refs/remotes/origin/main'
}

reviewed_hash() {
    local requested=$1
    [[ $requested =~ ^[0-9a-f]{7,40}$ ]] || fail 'Use the explicitly reviewed Git hash'
    commit=$(git_session rev-parse --verify 'refs/remotes/origin/main^{commit}')
    [[ $commit =~ ^[0-9a-f]{40}$ && $commit == "$requested"* ]] || fail 'Reviewed hash differs from origin/main'
    hash=${commit:0:7}
    tree=$home/run-$hash
    inside "$tree"
}

verify_tree() {
    local state
    [[ $(git -C "$tree" rev-parse --show-toplevel) == "$tree" ]] || fail 'Expected prepared worktree'
    [[ $(git -C "$tree" rev-parse --path-format=absolute --git-common-dir) == "$repo" ]] \
        || fail 'Worktree does not belong to the session repository'
    [[ $(git -C "$tree" rev-parse HEAD) == "$commit" ]] || fail 'Worktree HEAD differs from reviewed hash'
    [[ $(git -C "$tree" rev-parse --abbrev-ref HEAD) == HEAD ]] || fail 'Worktree HEAD must be detached'
    state=$(git -C "$tree" status --porcelain --untracked-files=normal)
    [[ -z $state ]] || fail 'Working tree is dirty'
}

prep() {
    inside "$repo"
    if [[ ! -d $repo ]]; then
        git init --bare "$repo"
        git_session remote add origin "$origin"
    fi
    refresh_main
    reviewed_hash "$1"
    if [[ ! -e $tree ]]; then git_session worktree add --detach "$tree" "$commit"; fi
    verify_tree
    cd "$tree"
    printf '\nDry queue plan (%s)\n' "$commit"
    DRY_RUN=1 "$ops/python" -m b200.night_queue --plan
    printf '\nFull queue plan (%s)\n' "$commit"
    DRY_RUN=0 "$ops/python" -m b200.night_queue --plan
}

# Check the same-hash dry execution and the manifest together. Dry-run comparison
# misses can exit 1, so inspect the finished queue and look for startup failures.
finished() {
    "$ops/python" - "$@" <<'PY'
import json
from pathlib import Path
import re
import sys

folder = Path(sys.argv[1])
expected = sys.argv[2:]
try:
    state = json.loads((folder / "queue_manifest.json").read_text(encoding="utf-8"))
    if state.get("measurements_valid") is False or state.get("settings", {}).get("measurements_valid") is False:
        raise ValueError("measurements are not valid for reports")
    jobs = state["jobs"]
    if (state["current"] != {} or not jobs or set(state["job_order"]) != set(jobs)
            or any(job["status"] not in {"completed", "failed", "skipped"} for job in jobs.values())):
        raise ValueError("queue has not finished")
    if expected:
        commit, log_name = expected
        log = Path(log_name).read_text(encoding="utf-8", errors="replace")
        if state["settings"]["commit"] != commit or state["settings"]["dry_run"] is not True:
            raise ValueError("dry-run manifest does not match the reviewed hash")
        if not re.search(r"\nSESSION_EXIT " + commit + r" [01]\n\Z", log):
            raise ValueError("dry run has no successful or completed-with-job-failures exit record")
        blocking = re.compile(
            r"traceback|missing dependency|ModuleNotFoundError|ImportError|"
            r"address already in use|EADDRINUSE|port[^\n]*(?:error|occupied|already|busy)|"
            r"(?:cannot|failed to|unable to|could not)\s+bind|server unstable|"
            r"failed to start|cannot refresh queue status|interrupted",
            re.IGNORECASE,
        )
        logs = (path for path in folder.rglob("*.log") if path.is_file() and not path.is_symlink())
        if (blocking.search(log) or any(blocking.search(job["reason"]) for job in jobs.values())
                or any(blocking.search(path.read_text(encoding="utf-8", errors="replace")) for path in logs)):
            raise ValueError("dry-run evidence contains an execution blocker; inspect its logs")
except (OSError, ValueError, KeyError, TypeError) as exc:
    sys.exit(f"Refusing to continue: {exc}")
PY
}

launch() {
    local mode=$1 session output console samples rc dry=0 max_memory=4096 max_util=30
    local name min_free='' clock utc_stamp
    local -a run_env=()
    if [[ $mode == functional ]]; then
        [[ ${DRY_RUN:-0} != 1 && ! -v DRY_GPU_MEMORY_LIMIT_MIB ]] ||
            fail 'FUNCTIONAL is incompatible with DRY_RUN=1 or DRY_GPU_MEMORY_LIMIT_MIB'
        min_free=${FUNC_MIN_FREE_MIB-90000}
        FUNC_GPU_UTIL=${FUNC_GPU_UTIL-0.45}
        FUNC_MAX_MINUTES=${FUNC_MAX_MINUTES-90}
        if [[ ! $min_free =~ ^[1-9][0-9]{4,5}$ ]] || (( min_free < 60000 || min_free > 140000 )); then
            fail 'FUNC_MIN_FREE_MIB must be a whole number from 60000 to 140000'
        fi
        [[ $FUNC_GPU_UTIL =~ ^0\.([34][0-9]*|5([0-4][0-9]*|50*)?)$ ]] ||
            fail 'FUNC_GPU_UTIL must be a decimal from 0.30 to 0.55'
        if [[ ! $FUNC_MAX_MINUTES =~ ^[1-9][0-9]{0,2}$ ]] || (( FUNC_MAX_MINUTES > 120 )); then
            fail 'FUNC_MAX_MINUTES must be a whole number from 1 to 120'
        fi
        clock=$(TZ=Asia/Kolkata date +%H%M)
        if [[ ! $clock =~ ^[0-9]{4}$ ]] || (( 10#$clock >= 1700 )); then
            fail 'Functional launches close at 17:00 Asia/Kolkata'
        fi
        run_env=("FUNC_MIN_FREE_MIB=$min_free" "FUNC_GPU_UTIL=$FUNC_GPU_UTIL"
                 "FUNC_MAX_MINUTES=$FUNC_MAX_MINUTES" "FUNCTIONAL=1" "OPS_PUBLISH=0")
        if [[ -v FUNC_BURSTGPT_DATA ]]; then run_env+=("FUNC_BURSTGPT_DATA=$FUNC_BURSTGPT_DATA"); fi
    fi
    local -a command session_env=()
    if [[ -n ${DRY_GPU_MEMORY_LIMIT_MIB:-} ]]; then
        # Dry-run-only. Utilization stays below 10%; real and F1 launches never accept it.
        [[ $mode == dry ]] || fail 'DRY_GPU_MEMORY_LIMIT_MIB is only valid for the dry command'
        { [[ $DRY_GPU_MEMORY_LIMIT_MIB =~ ^[0-9]+$ ]] && (( DRY_GPU_MEMORY_LIMIT_MIB >= 4096 && DRY_GPU_MEMORY_LIMIT_MIB <= 24576 )); } \
            || fail 'DRY_GPU_MEMORY_LIMIT_MIB must be a whole number from 4096 to 24576'
        max_memory=$DRY_GPU_MEMORY_LIMIT_MIB
        printf '%s\n' "WARNING: dry-run memory gate raised to $max_memory MiB (utilization gate unchanged)"
    fi
    refresh_main
    reviewed_hash "$2"
    verify_tree
    inside "$socket"
    if tmux_session list-sessions -F '#{session_name}' 2>/dev/null | grep -E '^(dry|real|f1|functional)-[0-9a-f]{7}$'; then
        fail 'A GPU session from this runbook is already active'
    fi
    if [[ $mode == real || $mode == f1 ]]; then
        finished "$sweeps/night-$hash-dry-run" "$commit" "$runs/dry-$hash.log"
    fi
    session=$mode-$hash
    output=$sweeps/night-$hash
    if [[ $mode == dry ]]; then dry=1; output+=-dry-run; fi

    if [[ $mode == functional ]]; then
        utc_stamp=$(date -u +%Y%m%dT%H%M%S%NZ)
        output=$sweeps/$session-$utc_stamp
    fi
    if [[ $mode == f1 ]]; then
        max_memory=954 max_util=5
        output=$sweeps/f1-$hash
        [[ ${F1_MAX_SEQS:-} =~ ^[1-9][0-9]*$ && -n ${F1_ALLOCATION:-} ]] \
            || fail 'Set the reviewed F1_MAX_SEQS and approved F1_ALLOCATION first'
        command=(-m b200.f1_clean_sweep --tier A --gpu-index "$gpu_index" --port 8000
                 --max-seqs "$F1_MAX_SEQS" --allocation "$F1_ALLOCATION" --out "$output")
    else
        command=(-m b200.night_queue --out "$output")
    fi

    console=$runs/$session.log
    if [[ $mode == functional ]]; then console=$runs/$session-$utc_stamp.log; fi
    inside "$output"
    inside "$console"
    [[ ! -e $console && ! -e $output ]] || fail 'Run artifacts already exist; inspect the recorded attempt'
    if ! samples=$(gpu_samples "$max_memory" "$max_util" "$min_free"); then
        printf '%s\n' "$samples"
        fail 'Launch refused by GPU gate'
    fi
    printf '%s\n' "$samples"
    if [[ $mode == functional ]]; then
        clock=$(TZ=Asia/Kolkata date +%H%M)
        if [[ ! $clock =~ ^[0-9]{4}$ ]] || (( 10#$clock >= 1700 )); then
            fail 'Functional launches close at 17:00 Asia/Kolkata'
        fi
    fi
    # The child writes its exit record after the queue has cleaned up its server.
    # Pass arguments directly to tmux, including values that contain spaces.
    (set -o noclobber; : > "$console") || fail 'Could not reserve a fresh session log'
    {
        printf '%s launch %s %s out=%s\n' "$(date -u +%FT%TZ)" "$mode" "$commit" "$output"
        printf '%s\n' "$samples"
    } >> "$dgx_log"
    # tmux may already have a server with a different environment.
    for name in PATH PIP_USER PYTHONDONTWRITEBYTECODE GIT_TERMINAL_PROMPT GCM_INTERACTIVE \
        TMPDIR XDG_CACHE_HOME MPLCONFIGDIR HF_HUB_CACHE HF_HOME HF_HUB_OFFLINE \
        VLLM_CACHE_ROOT VLLM_CONFIG_ROOT TRITON_CACHE_DIR CUDA_CACHE_PATH TORCHINDUCTOR_CACHE_DIR \
        CUDA_VISIBLE_DEVICES GPU_INDEX PORT MAX_BATCHED_TOKENS OPS_PUBLISH DRY_GPU_MEMORY_LIMIT_MIB; do
        session_env+=(-e "$name=${!name-}")
    done
    rc=0
    if [[ $mode == functional ]]; then run_env=(-u DRY_GPU_MEMORY_LIMIT_MIB "${run_env[@]}"); fi
    # The tmux child expands the script with its own positional arguments.
    # shellcheck disable=SC2016
    tmux_session new-session -d -s "$session" -c "$tree" "${session_env[@]}" bash -c '
        console=$1 dgx_log=$2 mode=$3 commit=$4
        shift 4
        "$@" >> "$console" 2>&1
        rc=$?
        printf "\nSESSION_EXIT %s %s\n" "$commit" "$rc" >> "$console"
        printf "%s exit %s %s rc=%s\n" "$(date -u +%FT%TZ)" "$mode" "$commit" "$rc" >> "$dgx_log"
        exit "$rc"
    ' bash "$console" "$dgx_log" "$mode" "$commit" \
        env -u FORCE -u FUNCTIONAL "${run_env[@]}" "DRY_RUN=$dry" "$ops/python" "${command[@]}" 9>&- || rc=$?
    if (( rc )); then
        printf '%s tmux launch failed %s %s rc=%s\n' "$(date -u +%FT%TZ)" "$mode" "$commit" "$rc" >> "$dgx_log"
        fail "tmux failed to start $session"
    fi
    printf 'Started %s. Output %s. Console %s\n' "$session" "$output" "$console"
}

gateway_running() {
    local metrics
    metrics=$(curl -fsS --noproxy '*' -m 2 http://127.0.0.1:8001/metrics) || return 1
    [[ $metrics == *'# HELP gateway_requests_total '* ]]
}

live_capture() {
    local frames=$2 directory pid
    [[ $frames =~ ^[1-9][0-9]*$ ]] || fail 'Provide a positive --frames count'
    # Live viewing does not perform a Git fetch during the measurement.
    reviewed_hash "$1"
    verify_tree
    if tmux_session list-sessions -F '#{session_name}' 2>/dev/null | grep -E '^functional-[0-9a-f]{7}$'; then
        fail 'Live measurement capture is disabled during functional runs'
    fi
    gateway_running || fail 'Gateway metrics are not available on port 8001'
    directory=$(mktemp -d "$runs/live-$hash-XXXXXXXX")
    cd "$tree"
    printf 'Live frames: %s\n' "$directory/metrics.jsonl"
    "$ops/python" -m live.live_stream --gateway http://127.0.0.1:8001 --vllm http://127.0.0.1:8000 \
        --frames "$frames" --out "$directory/metrics.jsonl" &
    pid=$!
    trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; exit 130' INT TERM
    while kill -0 "$pid" 2>/dev/null; do
        if ! gateway_running; then
            kill "$pid" 2>/dev/null || true
            wait "$pid" 2>/dev/null || true
            fail 'Gateway stopped; partial live capture retained'
        fi
        sleep 2
    done
    wait "$pid"
}

report() {
    local folder
    folder=$(realpath -e -- "$1")
    [[ -d $folder && $folder == "$sweeps"/night-* && ${folder#"$sweeps"/} != */* ]] \
        || fail 'Report input must be a finished night-* directory directly under ~/sweeps'
    finished "$folder"
    inside "$runs/reports"
    git_session show refs/remotes/origin/main:scripts/run_report.py |
        "$ops/python" - "$folder" --out "$runs/reports" --dgx-log "$dgx_log"
}

case ${1:-} in
    status) [[ $# == 1 ]] || fail 'Usage: status'; status; exit ;;
    prep|dry|real|f1|functional|report) [[ $# == 2 ]] || fail 'Expected one argument' ;;
    live) [[ $# == 4 && $3 == --frames ]] || fail 'Usage: live HASH --frames N' ;;
    *) usage; exit 2 ;;
esac

environment
inside "$runs"
inside "$sweeps"
inside "$TMPDIR"
inside "$XDG_CACHE_HOME"
inside "$dgx_log"
mkdir -p -- "$runs" "$TMPDIR" "$XDG_CACHE_HOME"
case $1 in
    live) live_capture "$2" "$4" ;;
    report) report "$2" ;;
    *)
        inside "$runs/gpu-session.lock"
        exec 9>> "$runs/gpu-session.lock"
        flock -n 9 || fail 'Another runbook launch or prep is in progress'
        if [[ $1 == prep ]]; then prep "$2"; else launch "$1" "$2"; fi
        ;;
esac
