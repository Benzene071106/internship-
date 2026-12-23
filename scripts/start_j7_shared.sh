#!/usr/bin/env bash
# Start J7 once, beside a fixed block of memory that someone else holds without computing.
#   nohup setsid bash scripts/start_j7_shared.sh > ~/j7_shared.log 2>&1 < /dev/null &
# Run it from a clean clone of main. Rules and reasons: docs/evidence/shared_gpu_amendment.md
set -euo pipefail

cd "$(dirname "$0")/.."
export SHARED_BASELINE_MIB=15324
need=${QUIET_SAMPLES:-30} deadline=$((SECONDS + ${WAIT_HOURS:-24} * 3600)) quiet=0
say() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
fail() { say "STOP: $*"; exit 1; }

if pgrep -af 'queue_j7\.sh|b200[./]f1_clean_sweep'; then fail "the old J7 watcher or a sweep is still running, see above"; fi
! compgen -G "$HOME/sweeps/j7-*" || fail "a J7 folder already exists"
command -v vllm >/dev/null || fail "vllm is not on PATH; run: source ~/venvs/ops/bin/activate"
ulimit -n 65536 2>/dev/null || (( $(ulimit -n) >= 8192 )) || fail "too few open files allowed: $(ulimit -n)"
say "waiting for $need samples in a row at $SHARED_BASELINE_MIB MiB (400 more or less) and under 5% use"
while (( quiet < need )); do
  (( SECONDS < deadline )) || fail "the GPU was never quiet for long enough"
  IFS=', ' read -r used busy < <(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits) || fail "nvidia-smi failed"
  if (( used >= SHARED_BASELINE_MIB - 400 && used <= SHARED_BASELINE_MIB + 400 && busy < 5 )); then
    quiet=$((quiet + 1))
  else
    say "not quiet: $used MiB, $busy %; counting again"
    quiet=0
  fi
  sleep "${SAMPLE_S:-10}"
done
out=$HOME/sweeps/j7-$(git rev-parse --short=7 HEAD)
say "starting J7 in $out"
unset FORCE DRY_RUN
exec python3 -m b200.f1_clean_sweep --tier F --gpu-index 0 --port 8000 --max-seqs 2048 \
  --allocation "dgx-j7-shared-$(date +%Y%m%d)" --out "$out"
