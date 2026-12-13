#!/usr/bin/env bash
# Run manually on the DGX after Stage 0, with the existing ops venv active.
# OUT must be new. Set MAX_BATCHED_TOKENS only if Stage 0 used an explicit override.
CONTROL=${CONTROL-none}
case "$CONTROL" in
  none|aa|delay10) ;;
  *) echo "Invalid CONTROL: expected none, aa or delay10" >&2; exit 2 ;;
esac
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  set -euo pipefail
  HERE="$(cd "$(dirname "$0")" && pwd)"
  export PIP_USER=0
  if [[ ${PORT:-8000} == 8001 ]]; then
    echo "vLLM must use a different port from the gateway (8001)." >&2
    exit 1
  fi
  if [[ -z ${GATEWAY_ACCEPTANCE_SERVER:-} ]]; then
    export OUT=${OUT:-$HOME/sweeps/gateway-acceptance-$(date +%Y%m%d-%H%M%S)-$$}
    mkdir -p "$(dirname "$OUT")"
    mkdir "$OUT"
    export GATEWAY_ACCEPTANCE=1
    export SHAPES=256:64 LEVELS=1 DURATION=120 WARMUP=30 STREAM_REQUESTS=1
    export MODEL=Qwen/Qwen3-32B-FP8 MAX_SEQS=512 MAX_LEN=4096 GPU_UTIL=0.85
    export VLLM_ATTENTION_BACKEND=FLASH_ATTN VLLM_USE_FLASHINFER_SAMPLER=0
    exec bash "$HERE/full_sweep.sh"
  fi

  # The night queue owns vLLM and gives each arm a fresh directory.
  mapfile -t server < "$GATEWAY_ACCEPTANCE_SERVER"
  BASE=${server[0]}
  alias=${server[1]}
  VPID=${server[2]}
  export GPU_INDEX=${server[3]}
  gpu_uuid=${server[4]}
  server_log=${server[5]}
  MODEL=${server[6]}
  fail() { echo "$*" >&2; exit 1; }
  log() { echo "$*" >&2; }
  verify_identity() {
    local current
    kill -0 "$VPID" 2>/dev/null &&
      python3 "$HERE/sweep_manifest.py" server "$BASE" "$alias" || return 1
    current=$(nvidia-smi -i "$GPU_INDEX" --query-gpu=uuid --format=csv,noheader) || return 1
    [[ ${current//[[:space:]]/} == "$gpu_uuid" ]]
  }
  trap cleanup_gateway_acceptance EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
fi

# Sourced by full_sweep.sh after GPU preflight, lock acquisition and server identity checks.
gateway_pid=""
arm_gpu_pid=""
start_arm_gpu_samples() {
  local level=$1 arm=$2
  local -a gpu_query=(nvidia-smi)
  if command -v stdbuf >/dev/null; then gpu_query=(stdbuf -oL nvidia-smi); fi
  (set -o noclobber; exec "${gpu_query[@]}" -i "$GPU_INDEX" \
    --query-gpu=timestamp,utilization.gpu,memory.used --format=csv,noheader,nounits --loop=2 \
    > "$OUT/$level-${arm}_gpu.csv" 2> "$OUT/$level-${arm}_gpu.log") &
  arm_gpu_pid=$!
}
stop_arm_gpu_samples() {
  if [[ -n $arm_gpu_pid ]]; then
    kill "$arm_gpu_pid" 2>/dev/null || true
    wait "$arm_gpu_pid" 2>/dev/null || true
    arm_gpu_pid=""
  fi
}
cleanup_gateway_acceptance() {
  stop_arm_gpu_samples
  if [[ -n $gateway_pid ]]; then
    kill -TERM -- "-$gateway_pid" 2>/dev/null || true
    wait "$gateway_pid" 2>/dev/null || true
    gateway_pid=""
  fi
}

start_acceptance_gateway() {
  python3 - "$root" "$BASE" "$OUT" <<'PY' || fail "Cannot reserve gateway configuration or port 8001"
import json
from pathlib import Path
import socket
import sys

import yaml

root, upstream, out = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
with socket.socket() as sock:
    if sys.platform != "win32":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 8001))
config = yaml.safe_load((root / "configs/gateway.yaml").read_text(encoding="utf-8"))
config.update(upstream_url=upstream, port=8001, log_path=str(out / "gateway_requests.jsonl"),
              slos_path=str(root / "configs/slos.yaml"))
with (out / "gateway.json").open("x", encoding="utf-8") as file:
    json.dump(config, file)
PY

  (set -o noclobber; : > "$OUT/gateway.log") || fail "Cannot reserve gateway log"
  unset OPS_GATEWAY_TEST_DELAY_MS
  if [[ $CONTROL == delay10 ]]; then export OPS_GATEWAY_TEST_DELAY_MS=10; fi
  setsid bash -c '
    if [[ -n ${GATEWAY_ACCEPTANCE_PID_DIR:-} ]]; then
      pid=$BASHPID
      read -r stat < "/proc/$pid/stat" || exit 1
      read -ra fields <<< "${stat##*) }"
      read -r boot < /proc/sys/kernel/random/boot_id || exit 1
      printf "%s:%s\n" "$boot" "${fields[19]}" > "$GATEWAY_ACCEPTANCE_PID_DIR/$pid" || exit 1
    fi
    exec "$@"
  ' gateway python3 -m gateway --config "$OUT/gateway.json" >> "$OUT/gateway.log" 2>&1 &
  gateway_pid=$!
  deadline=$((SECONDS + 30))
  until curl -sf -m 2 "$gateway/health" >/dev/null; do
    kill -0 "$gateway_pid" 2>/dev/null || fail "Gateway exited during startup"
    (( SECONDS < deadline )) || fail "Gateway health check timed out"
    sleep 1
  done
}

arm_cache_salt() {
  printf '%s-%s-%s-%s:%s' "${GATEWAY_ACCEPTANCE_JOB:-gateway}" "$CONTROL" "$1" "$2" "$OUT"
}

run_gateway_acceptance() {
  local root gateway level arm endpoint status deadline duration warmup arm_duration arm_warmup seed cache_salt
  local -a levels arms drain_args
  root="$(cd "$HERE/.." && pwd)" || fail "Cannot locate the checkout"
  gateway="http://127.0.0.1:8001"
  OUT="$(cd "$OUT" && pwd)" || fail "Cannot resolve output directory"
  cd "$root" || fail "Cannot enter the checkout"

  local -a profile_args=()
  if [[ $CONTROL != aa ]]; then
    start_acceptance_gateway
    profile_args=(--profile-gateway-pid "$gateway_pid")
  fi

  levels=(10 20)
  duration=120
  warmup=30
  if [[ ${DRY_RUN:-0} == 1 ]]; then levels=(10); duration=30; warmup=1; fi
  drain_args=()
  if [[ -n ${GATEWAY_ACCEPTANCE_RATE:-} ]]; then
    levels=("$GATEWAY_ACCEPTANCE_RATE")
    duration=${GATEWAY_ACCEPTANCE_DURATION:-120}
    warmup=${GATEWAY_ACCEPTANCE_WARMUP:-30}
  fi
  if [[ ${GATEWAY_ACCEPTANCE_PREVIOUS_NOT_DRAINED:-0} == 1 ]]; then
    drain_args=(--previous-not-drained)
  fi
  for level in "${levels[@]}"; do
    arms=(direct_1 gateway_1 direct_2 gateway_2)
    if [[ -n ${GATEWAY_ACCEPTANCE_SERVER:-} && ${GATEWAY_ACCEPTANCE_ALL_ARMS:-0} != 1 ]]; then
      arms=("$GATEWAY_ACCEPTANCE_ARM")
    elif [[ $level == "${levels[0]}" ]]; then
      arms=(warmup "${arms[@]}")
    fi
    for arm in "${arms[@]}"; do
      verify_identity || fail "vLLM or GPU identity check failed before $level/$arm"
      [[ $CONTROL == aa ]] || kill -0 "$gateway_pid" 2>/dev/null || fail "Gateway is no longer running"
      endpoint=$BASE
      if [[ $CONTROL != aa && $arm == gateway_* ]]; then endpoint=$gateway; fi
      arm_duration=$duration
      arm_warmup=$warmup
      seed=7
      if [[ $arm == warmup ]]; then
        arm_duration=30
        arm_warmup=1
        seed=41
      fi
      log "Rate $level req/s, $arm, $arm_warmup s warmup + $arm_duration s workload"
      [[ ! -e $OUT/$level-$arm.csv && ! -e $OUT/${level}-${arm}_requests.csv ]] ||
        fail "Refusing to overwrite $level/$arm data"
      cache_salt=$(arm_cache_salt "$level" "$arm")
      start_arm_gpu_samples "$level" "$arm"
      if python3 -m b200.loadtest --model "$MODEL" --base "$endpoint" --metrics-base "$BASE" \
        --levels 1 --rate "$level" --seed "$seed" --cache-salt "$cache_salt" --prompt-len 256 --max-tokens 64 --duration "$arm_duration" --warmup "$arm_warmup" --stream "${drain_args[@]}" \
        --vllm-pid "$VPID" --vllm-log "$server_log" "${profile_args[@]}" \
        --out "$OUT/$level-$arm.csv" | tee "$OUT/$level-$arm.log"; then
        status=0
      else
        local -a pipeline_status=("${PIPESTATUS[@]}")
        status=${pipeline_status[0]}
        [[ ${pipeline_status[1]} == 0 ]] || { stop_arm_gpu_samples; fail "Cannot write log for $level/$arm"; }
      fi
      stop_arm_gpu_samples
      python3 -c 'import sys; from pathlib import Path; from bench.b200_gateway_results import save_gpu_summary; save_gpu_summary(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3])' \
        "$OUT" "$level" "$arm" || log "GPU sampling summary unavailable for $level/$arm"
      [[ $status == 0 || $status == 2 ]] || fail "Load test exited $status at $level/$arm"
      drain_args=()
      if ! python3 -c 'import csv,sys; sys.exit(next(csv.DictReader(open(sys.argv[1])))["drained"] != "True")' "$OUT/$level-$arm.csv"; then
        drain_args=(--previous-not-drained)
      fi
      verify_identity || fail "vLLM or GPU identity check failed after $level/$arm"
      [[ $CONTROL == aa ]] || kill -0 "$gateway_pid" 2>/dev/null || fail "Gateway exited during $level/$arm"
    done
  done

  if [[ -n ${GATEWAY_ACCEPTANCE_SERVER:-} ]]; then
    if [[ ${GATEWAY_ACCEPTANCE_ALL_ARMS:-0} != 1 ]]; then return 0; fi
    commit=${GIT_COMMIT:-$(git rev-parse HEAD)}
  fi

  [[ ! -e $OUT/acceptance.json && ! -e $OUT/acceptance.md ]] || fail "Acceptance report already exists"
  python3 -m bench.b200_gateway_results "$OUT" "$commit" --rates "${levels[@]}" --duration "$duration" --control "$CONTROL"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then run_gateway_acceptance; fi
