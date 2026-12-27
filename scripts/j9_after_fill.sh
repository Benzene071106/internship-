#!/usr/bin/env bash
# J9, once the disturbed cells of J7 and J8 are measured again. Then the disturbed cells of J9 itself. It scores nothing.
#   nohup setsid bash scripts/j9_after_fill.sh > ~/j9_after_fill.log 2>&1 < /dev/null &
# Run it from a clean clone of its own, with the ops venv active and the tag j9-approved on the newest main.
set -euo pipefail

{
cd "$(dirname "$0")/.."
export SHARED_BASELINE_MIB=15324 WAIT_HOURS=${WAIT_HOURS:-48}
# Its own name must not hold "queue_open_loop": fill_cells.sh waits for such a process, and this script waits for fill_cells.sh.
while pgrep -f 'scripts/fill_cells\.sh' >/dev/null; do sleep "${POLL_S:-60}"; done
j8=$(grep -ls '"status": "COMPLETE"' ~/sweeps/{,fill-}j8-*/f1_grid_manifest.json | head -1) || true
[[ -n $j8 ]] || { echo "STOP: no COMPLETE J8 folder"; exit 1; }
JOB=j9 TIER=H bash scripts/queue_open_loop.sh "$(dirname "$j8")" || echo "J9 ended early, see above"
git checkout -q main
bash scripts/fill_cells.sh
exit
}
