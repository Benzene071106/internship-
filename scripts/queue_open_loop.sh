#!/usr/bin/env bash
# Start an open-loop sweep (tier G, tier H with JOB=j9 TIER=H, or the fixed-client tier I with JOB=j10 TIER=I) once, after another sweep is COMPLETE and when the GPU is idle.
#   nohup setsid bash scripts/queue_open_loop.sh ~/sweeps/j7-<commit> > ~/j8_queue.log 2>&1 < /dev/null &
# Run it from a clean clone of its own. It needs the tag <job>-approved on the current main. It never forces anything.
set -euo pipefail

cd "$(dirname "$0")/.."
after=${1:?Give the directory of the sweep to wait for}
job=${JOB:-j8} tier=${TIER:-G}
[[ $job:$tier == j8:G || $job:$tier == j9:H || $job:$tier == j10:I ]] || { echo "unknown job $job with tier $tier"; exit 1; }
deadline=$((SECONDS + ${WAIT_HOURS:-24} * 3600))
say() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
fail() { say "STOP: $*"; exit 1; }

[[ -z $(git status --porcelain --untracked-files=normal) ]] || fail "the clone is not clean"
wait_for() {
  local what=$1
  shift
  say "waiting for $what"
  until "$@"; do
    (( SECONDS < deadline )) || fail "gave up waiting for $what"
    sleep "${POLL_S:-60}"
  done
  say "ok: $what"
}
finished() { grep -q '"status": "COMPLETE"' "$after/f1_grid_manifest.json" 2>/dev/null; }
approved() {
  git fetch -q origin main 2>/dev/null && git fetch -q origin "refs/tags/$job-approved" 2>/dev/null || return 1
  commit=$(git rev-parse "FETCH_HEAD^{commit}") && git fetch -q origin main && [[ $commit == "$(git rev-parse FETCH_HEAD)" ]]
}
idle() {
  local used busy base=${SHARED_BASELINE_MIB:-0}  # docs/evidence/shared_gpu_amendment.md
  for _ in 1 2 3 4; do
    IFS=, read -r used busy < <(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits) || return 1
    (( busy < 5 && (used <= 954 || (used >= base - 400 && used <= base + 400)) )) || return 1
    sleep "${SAMPLE_S:-15}"
  done
  if (( used <= 954 )); then unset SHARED_BASELINE_MIB; fi  # The other tenant has left: the original gate applies.
}
wait_for "$after to be COMPLETE" finished
wait_for "the tag $job-approved on the current main" approved
wait_for "an idle GPU" idle
git checkout -q --detach "$commit"
out=$HOME/sweeps/$job-${commit:0:7}
[[ ! -e $out ]] || fail "$out already exists"
ulimit -n 65536 2>/dev/null || (( $(ulimit -n) >= 8192 )) || fail "too few open files allowed: $(ulimit -n)"
say "starting tier $tier in $out"
exec python3 -m b200.f1_clean_sweep --tier "$tier" --gpu-index 0 --port 8000 --max-seqs 2048 \
  --allocation "dgx-$job-$(date +%Y%m%d)" --out "$out"
