#!/usr/bin/env bash
# The unattended night on the DGX: J8, J6, J3, J9 and the prefix sweep, one after the other. Order and reasons: docs/dgx_day.md.
#   nohup setsid bash scripts/night.sh > ~/night.log 2>&1 < /dev/null &
# A job that fails does not stop the ones after it. Every job starts only on an idle GPU, for which this waits up to 3 hours.
# It forces nothing. To stop: kill -TERM -- -PID, with the PID from the first line of the log. That also stops our vLLM.
set -uo pipefail

cd "$(dirname "$0")/.."
export WAIT_HOURS=${WAIT_HOURS:-3}
say() { printf '%s night: %s\n' "$(date '+%F %T')" "$*"; }
complete() { grep -qs '"status": "COMPLETE"' "$HOME"/sweeps/"$1"-*/f1_grid_manifest.json; }
idle() {
  local used busy
  for _ in 1 2 3 4; do
    IFS=, read -r used busy < <(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits) || return 1
    (( used <= 954 && busy < 5 )) || return 1
    sleep "${SAMPLE_S:-15}"
  done
}
job() {
  local name=$1 deadline=$((SECONDS + WAIT_HOURS * 3600)) code=0
  shift
  say "$name: waiting for an idle GPU"
  until idle; do
    (( SECONDS < deadline )) || { say "$name: SKIPPED, the GPU was never free for $WAIT_HOURS h"; summary+=("$name: skipped"); return; }
    sleep "${POLL_S:-60}"
  done
  say "$name: started"
  "$@" || code=$?
  say "$name: ended with exit code $code"
  summary+=("$name: exit code $code")
}

ulimit -n 65536 2>/dev/null || ulimit -n "$(ulimit -Hn)"
say "PID $$"
summary=()
if complete j7; then
  job J8 bash scripts/queue_open_loop.sh "$(compgen -G "$HOME/sweeps/j7-*" | head -1)"
else
  summary+=("J8: skipped, J7 is not COMPLETE")
fi
job J6 env CASES=1 bash scripts/dgx_f3_coalitions.sh
job J3 python3 -m forecast.j3 collect --gpu-index 0 --allocation "dgx-j3-$(date +%Y%m%d)" --out "$HOME/sweeps/j3-$(git rev-parse --short=7 HEAD)"
if complete j8; then
  job J9 env JOB=j9 TIER=H bash scripts/queue_open_loop.sh "$(compgen -G "$HOME/sweeps/j8-*" | head -1)"
  job "prefix sweep" bash scripts/run_probe.sh prefix
else
  summary+=("J9 and the prefix sweep: skipped, J8 is not COMPLETE")
fi
say "done"
printf '  %s\n' "${summary[@]}"
