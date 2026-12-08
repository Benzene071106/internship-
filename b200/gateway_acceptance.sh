#!/usr/bin/env bash
# Run manually on the DGX after Stage 0, with the existing ops venv active.
# OUT must be new. Set MAX_BATCHED_TOKENS only if Stage 0 used an explicit override.
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  set -euo pipefail
  HERE="$(cd "$(dirname "$0")" && pwd)"
  export OUT=${OUT:-$HOME/sweeps/gateway-acceptance-$(date +%Y%m%d-%H%M%S)-$$}
  mkdir -p "$(dirname "$OUT")"
  if [[ \${PORT:-8000} == 8001 ]]; then
    echo "vLLM must use a different port from the gateway (8001)." >&2
    exit 1
  fi
  mkdir "$OUT"
  export GATEWAY_ACCEPTANCE=1 FORCE=0 PIP_USER=0
  export SHAPES=256:64 LEVELS=64,256,512 DURATION=120 WARMUP=30 STREAM_REQUESTS=1
  export MODEL=Qwen/Qwen3-32B-FP8 MAX_SEQS=512 MAX_LEN=4096 GPU_UTIL=0.85
  export VLLM_ATTENTION_BACKEND=FLASH_ATTN VLLM_USE_FLASHINFER_SAMPLER=0
  exec bash "$HERE/full_sweep.sh"
fi

# Sourced by full_sweep.sh after GPU preflight, lock acquisition and server identity checks.
gateway_pid=""
cleanup_gateway_acceptance() {
  if [[ -n $gateway_pid ]]; then
    kill -TERM -- "-$gateway_pid" 2>/dev/null || true
    wait "$gateway_pid" 2>/dev/null || true
    gateway_pid=""
  fi
}

run_gateway_acceptance() {
  local root gateway level first second arm endpoint status deadline
  root="$(cd "$HERE/.." && pwd)" || fail "Cannot locate the checkout"
  gateway="http://127.0.0.1:8001"
  OUT="$(cd "$OUT" && pwd)" || fail "Cannot resolve output directory"
  cd "$root" || fail "Cannot enter the checkout"

  python3 - "$root" "$BASE" "$OUT" <<'PY' || fail "Cannot reserve gateway configuration or port 8001"
import json
from pathlib import Path
import socket
import sys

import yaml

root, upstream, out = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 8001))
config = yaml.safe_load((root / "configs/gateway.yaml").read_text(encoding="utf-8"))
config.update(upstream_url=upstream, port=8001, log_path=str(out / "gateway_requests.jsonl"),
              slos_path=str(root / "configs/slos.yaml"))
with (out / "gateway.json").open("x", encoding="utf-8") as file:
    json.dump(config, file)
PY

  (set -o noclobber; : > "$OUT/gateway.log") || fail "Cannot reserve gateway log"
  setsid python3 -m gateway --config "$OUT/gateway.json" >> "$OUT/gateway.log" 2>&1 &
  gateway_pid=$!
  deadline=$((SECONDS + 30))
  until curl -sf -m 2 "$gateway/health" >/dev/null; do
    kill -0 "$gateway_pid" 2>/dev/null || fail "Gateway exited during startup"
    (( SECONDS < deadline )) || fail "Gateway health check timed out"
    sleep 1
  done

  first=direct
  second=gateway
  for level in 64 256 512; do
    for arm in "$first" "$second"; do
      verify_identity || fail "vLLM or GPU identity check failed before $level/$arm"
      kill -0 "$gateway_pid" 2>/dev/null || fail "Gateway is no longer running"
      endpoint=$BASE
      if [[ $arm == gateway ]]; then endpoint=$gateway; fi
      log "Level $level, $arm, 30 s warmup + 120 s measurement"
      [[ ! -e $OUT/$level-$arm.csv && ! -e $OUT/${level}-${arm}_requests.csv ]] ||
        fail "Refusing to overwrite $level/$arm data"
      python3 -m b200.loadtest --model "$MODEL" --base "$endpoint" --metrics-base "$BASE" \
        --levels "$level" --prompt-len 256 --max-tokens 64 --duration 120 --warmup 30 --stream \
        --vllm-pid "$VPID" --profile-gateway-pid "$gateway_pid" \
        --out "$OUT/$level-$arm.csv" | tee "$OUT/$level-$arm.log"
      status=${PIPESTATUS[0]}
      [[ $status == 0 || $status == 2 ]] || fail "Load test exited $status at $level/$arm"
      verify_identity || fail "vLLM or GPU identity check failed after $level/$arm"
      kill -0 "$gateway_pid" 2>/dev/null || fail "Gateway exited during $level/$arm"
    done
    if [[ $first == direct ]]; then
      first=gateway; second=direct
    else
      first=direct; second=gateway
    fi
  done

  [[ ! -e $OUT/acceptance.json && ! -e $OUT/acceptance.md ]] || fail "Acceptance report already exists"
  python3 -m bench.b200_gateway_results "$OUT" "$commit" | tee "$OUT/acceptance.md"
}
