#!/usr/bin/env bash
# Measure again the cells of J7, J8 and J9 that a visitor disturbed, and only those. Rule: docs/evidence/cell_rule_amendment.md
#   nohup setsid bash scripts/fill_cells.sh > ~/fill_cells.log 2>&1 < /dev/null &
# Run it from a clean clone of main, with the ops venv active. It waits for running sweeps, stops nothing and scores nothing.
set -euo pipefail

{
cd "$(dirname "$0")/.."
export SHARED_BASELINE_MIB=15324
need=${QUIET_SAMPLES:-30} deadline=$((SECONDS + ${WAIT_HOURS:-24} * 3600))
say() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
fail() { say "STOP: $*"; exit 1; }
command -v vllm >/dev/null || fail "vllm is not on PATH; run: source ~/venvs/ops/bin/activate"
ulimit -n 65536 2>/dev/null || (( $(ulimit -n) >= 8192 )) || fail "too few open files allowed: $(ulimit -n)"
unset FORCE DRY_RUN

wait_quiet() {
  local quiet=0 used busy
  say "waiting until no sweep runs and the GPU stands at $SHARED_BASELINE_MIB MiB, under 5% use, $need times in a row"
  while (( quiet < need )); do
    (( SECONDS < deadline )) || fail "the GPU was never quiet for long enough"
    IFS=', ' read -r used busy < <(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits) || fail "nvidia-smi failed"
    if ! pgrep -f 'queue_open_loop|b200[./]f1_clean_sweep' >/dev/null \
      && (( used >= SHARED_BASELINE_MIB - 400 && used <= SHARED_BASELINE_MIB + 400 && busy < 5 )); then quiet=$((quiet + 1)); else quiet=0; fi
    sleep "${SAMPLE_S:-10}"
  done
}

for job in j7:F j8:G j9:H; do
  name=${job%:*} tier=${job#*:}
  for round in 1 2 3; do
    wait_quiet
    shopt -s nullglob
    runs=()
    for run in ~/sweeps/{disturbed-,,fill-}"$name"-*; do
      # A run that ended before its first cell has nothing to give.
      if grep -q kv_cache_tokens "$run/f1_grid_manifest.json" 2>/dev/null; then runs+=("$run"); fi
    done
    (( ${#runs[@]} )) || { say "no $name run found"; break; }
    code=0; python3 -m b200.clean_cells "${runs[@]}" || code=$?
    if (( code == 0 )); then say "$name: every cell counts"; break; fi
    (( code == 3 )) || { say "$name: not filled, see above"; break; }
    git pull -q --ff-only || fail "git pull failed"
    say "$name: round $round"
    python3 -m b200.f1_clean_sweep --tier "$tier" --gpu-index 0 --port 8000 --max-seqs 2048 --fill "${runs[@]}" \
      --allocation "dgx-fill-$name-$(date +%Y%m%d)" --out ~/sweeps/"fill-$name-$(date +%m%d-%H%M%S)" || say "$name: round $round failed"
  done
done
say "done; nothing was scored"
exit
}
