#!/usr/bin/env bash
# The unattended night on the DGX: J8, J6, J3, J9 and the prefix sweep, one after the other. Order and reasons: docs/dgx_day.md.
#   nohup setsid bash scripts/night.sh > ~/night.log 2>&1 < /dev/null &
# A job that fails does not stop the ones after it. Every job starts only on an idle GPU, for which this waits up to 3 hours.
# It forces nothing. To stop: kill -TERM -- -PID, with the PID from the first line of the log. That also stops our vLLM.
set -uo pipefail

cd "$(dirname "$0")/.."
export WAIT_HOURS=${WAIT_HOURS:-3}
say() { printf '%s night: %s\n' "$(date '+%F %T')" "$*"; }
complete() {  # Print the folder of the COMPLETE sweep. A stopped one may lie next to it.
  local found
  found=$(grep -ls '"status": "COMPLETE"' "$HOME"/sweeps/"$1"-*/f1_grid_manifest.json | head -1)
  [[ -n $found ]] && dirname "$found"
}
completed_j6() {  # Older F3 runs have the same kind of folder, but no cases.
  local cases
  for cases in "$HOME"/sweeps/dgx-f3-coalitions-*/coalitions/f3_cases.jsonl; do
    if grep -qs '"status": "completed"' "${cases%/coalitions/*}/manifest.json"; then return 0; fi
  done
  return 1
}
set_aside() {  # A stopped run left its folder. The job needs the name, and a run without an end is never scored.
  local folder
  for folder in "$HOME"/sweeps/"$1"-*; do
    [[ -d $folder ]] || continue
    if grep -qs '"status": "COMPLETE"' "$folder/f1_grid_manifest.json" || compgen -G "$folder/*result.json" >/dev/null; then continue; fi
    mv "$folder" "$HOME/sweeps/stopped-$(date +%Y%m%d-%H%M%S)-${folder##*/}" && say "set aside ${folder##*/}, left from a stopped run"
  done
}
tagged() {  # J8 and J9 would wait for this tag for hours, on an idle GPU.
  local main tag
  main=$(git ls-remote origin refs/heads/main | cut -f1)
  tag=$(git ls-remote origin "refs/tags/$1-approved" "refs/tags/$1-approved^{}" | tail -1 | cut -f1)
  [[ -n $main && $main == "$tag" ]] || { say "WARNING: the tag $1-approved is not on the newest main, so ${1^^} will be skipped"; return 1; }
}
idle() {
  local used busy base=${SHARED_BASELINE_MIB:-0}  # docs/evidence/shared_gpu_amendment.md
  for _ in 1 2 3 4; do
    IFS=, read -r used busy < <(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits) || return 1
    (( busy < 5 && (base ? used >= base - 400 && used <= base + 400 : used <= 954) )) || return 1
    sleep "${SAMPLE_S:-15}"
  done
}
job() {
  local name=$1 prefix=$2 deadline=$((SECONDS + WAIT_HOURS * 3600)) code=0
  shift 2
  say "$name: waiting for an idle GPU"
  until idle; do
    (( SECONDS < deadline )) || { say "$name: SKIPPED, the GPU was never free for $WAIT_HOURS h"; summary+=("$name: skipped"); return; }
    sleep "${POLL_S:-60}"
  done
  set_aside "$prefix"  # The GPU is idle, so nothing is writing there.
  say "$name: started"
  "$@" || code=$?
  say "$name: ended with exit code $code"
  summary+=("$name: exit code $code")
}

ulimit -n 65536 2>/dev/null || ulimit -n "$(ulimit -Hn)"
say "PID $$"
summary=()
tagged j9 || true  # Said now, while someone may still be reading.
# J8's plan does not need J7. If J7 stopped, J8 may follow the older sweep of the same server instead.
if ! before=$(complete j7 || complete onerun); then
  summary+=("J8: skipped, neither J7 nor onerun is COMPLETE")
elif complete j8 >/dev/null; then
  summary+=("J8: already COMPLETE, not repeated")
elif ! tagged j8; then
  summary+=("J8: skipped, no tag on the newest main")
else
  job J8 j8 bash scripts/queue_open_loop.sh "$before"
fi
if completed_j6; then summary+=("J6: already completed, not repeated"); else job J6 j6 env CASES=1 bash scripts/dgx_f3_coalitions.sh; fi
if complete j3 >/dev/null; then summary+=("J3: already COMPLETE, not repeated"); else
  job J3 j3 python3 -m forecast.j3 collect --gpu-index 0 --allocation "dgx-j3-$(date +%Y%m%d)" --out "$HOME/sweeps/j3-$(git rev-parse --short=7 HEAD)"
fi
if j8=$(complete j8); then
  if complete j9 >/dev/null; then summary+=("J9: already COMPLETE, not repeated"); elif tagged j9; then job J9 j9 env JOB=j9 TIER=H bash scripts/queue_open_loop.sh "$j8"; else summary+=("J9: skipped, no tag on the newest main"); fi
  job "prefix sweep" prefix bash scripts/run_probe.sh prefix
else
  summary+=("J9 and the prefix sweep: skipped, J8 is not COMPLETE")
fi
say "done"
printf '  %s\n' "${summary[@]}"
