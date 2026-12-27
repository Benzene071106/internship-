#!/usr/bin/env bash
# Start J8, and only J8, as soon as the running J7 has ended, whether it finished or stopped.
#   SHARED_BASELINE_MIB=15324 nohup setsid bash scripts/j8_after_j7.sh > ~/j8_queue.log 2>&1 < /dev/null &
# It never touches J7. To stop it: kill -TERM -- -PID, with the PID from the first line of the log. That also stops J8.
set -uo pipefail

cd "$(dirname "$0")/.."
complete() { grep -ls '"status": "COMPLETE"' "$HOME"/sweeps/"$1"-*/f1_grid_manifest.json | head -1 | grep .; }
echo "PID $$: waiting for J7 to end"
while pgrep -f 'start_j7_shared|b200[./]f1_clean_sweep' >/dev/null; do sleep "${POLL_S:-20}"; done
# J8's plan does not need J7. If J7 stopped, J8 follows the older sweep of the same server.
before=$(complete j7 || complete onerun) || { echo "STOP: neither J7 nor onerun is COMPLETE"; exit 1; }
echo "$(date '+%F %T') J7 has ended; J8 follows ${before%/*}"
exec bash scripts/queue_open_loop.sh "${before%/*}"
