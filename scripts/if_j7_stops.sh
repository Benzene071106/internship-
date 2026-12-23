#!/usr/bin/env bash
# Wait for the running J7 to end. If it stopped before its end, run the other jobs of scripts/night.sh, J8 first, so the GPU is not idle.
#   SHARED_BASELINE_MIB=15324 nohup setsid bash scripts/if_j7_stops.sh > ~/night.log 2>&1 < /dev/null &
# It never touches J7. To stop it: kill -TERM -- -PID, with the PID from the first line of the log.
set -uo pipefail

cd "$(dirname "$0")/.."
echo "PID $$: waiting for J7 to end"
while pgrep -f 'start_j7_shared|b200[./]f1_clean_sweep' >/dev/null; do sleep "${POLL_S:-60}"; done
if grep -qs '"status": "COMPLETE"' "$HOME"/sweeps/j7-*/f1_grid_manifest.json; then
  echo "$(date '+%F %T') J7 is COMPLETE. Nothing started: the alignment probe comes next (docs/dgx_day.md)"
  exit 0
fi
echo "$(date '+%F %T') J7 stopped before its end, starting the other jobs"
exec bash scripts/night.sh
