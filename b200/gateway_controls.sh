#!/usr/bin/env bash
# Manual runs start vLLM for each mode. The night queue supplies its shared server.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
cd "$here/.."
controls=(aa delay10 none)
case "${CONTROL-all}" in
  all) ;;
  aa|delay10|none) controls=("$CONTROL") ;;
  *) echo "Invalid CONTROL: expected none, aa or delay10" >&2; exit 2 ;;
esac
duration=60
warmup=15
if [[ ${DRY_RUN:-0} == 1 ]]; then duration=30; warmup=1; fi
duration=${CONTROL_DURATION:-$duration}
warmup=${CONTROL_WARMUP:-$warmup}
case "${1:-}" in
  --plan)
    for control in "${controls[@]}"; do
      echo "CONTROL=$control | 10 req/s | $duration s measurement + $warmup s warmup per arm | warmup (30 s discarded) direct_1 gateway_1 direct_2 gateway_2"
    done
    exit 0 ;;
  "") ;;
  *) echo "Usage: bash b200/gateway_controls.sh [--plan]" >&2; exit 2 ;;
esac
out=${OUT:-"$HOME/sweeps/gateway-controls-$(date +%Y%m%d-%H%M%S)-$$"}
mkdir -p "$(dirname "$out")"
mkdir "$out"
for control in "${controls[@]}"; do
  # Shared-server acceptance expects its isolated output directory to exist.
  if [[ -n ${GATEWAY_ACCEPTANCE_SERVER:-} ]]; then mkdir "$out/$control"; fi
  if GATEWAY_ACCEPTANCE_JOB=${GATEWAY_ACCEPTANCE_JOB:-gateway-controls} CONTROL=$control OUT="$out/$control" GATEWAY_ACCEPTANCE_RATE=10 \
      GATEWAY_ACCEPTANCE_DURATION="$duration" GATEWAY_ACCEPTANCE_WARMUP="$warmup" \
      GATEWAY_ACCEPTANCE_ALL_ARMS=1 bash "$here/gateway_acceptance.sh"; then
    continue
  fi
  echo "Control $control exited nonzero; retaining output and continuing." >&2
done
python3 -m bench.gateway_controls "$out" --duration "$duration" --controls "${controls[@]}"
