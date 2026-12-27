#!/usr/bin/env bash
# Run one vLLM server and sweep every configured request shape and concurrency.
#
#   tmux new -d -s sweep 'source ~/venvs/ops/bin/activate; bash ~/internship-/b200/full_sweep.sh 2>&1 | tee ~/sweep.out'
#
# Settings (env vars): MODEL, LEVELS, SHAPES ("prompt:output" pairs), DURATION, WARMUP,
# MAX_SEQS, MAX_LEN, MAX_BATCHED_TOKENS, STREAM_REQUESTS=1, GPU_UTIL, PORT, OUT, FORCE=1,
# CUDA_VISIBLE_DEVICES (one index or GPU UUID), HF_HOME, VLLM_ATTENTION_BACKEND, OPS_API_KEY.
set -uo pipefail

MODEL=${MODEL:-Qwen/Qwen3-32B-FP8}
LEVELS=${LEVELS:-16,32,64,128,192,256,384,512}
SHAPES=${SHAPES:-"256:64 256:512 2048:64 2048:512"}
DURATION=${DURATION:-240}
WARMUP=${WARMUP:-30}
MAX_SEQS=${MAX_SEQS:-512}
MAX_LEN=${MAX_LEN:-4096}
MAX_BATCHED_TOKENS=${MAX_BATCHED_TOKENS:-}
GPU_UTIL=${GPU_UTIL:-0.85}
PORT=${PORT:-8000}
STREAM_REQUESTS=${STREAM_REQUESTS:-0}
export HF_HOME=${HF_HOME:-$HOME/hf}
export VLLM_ATTENTION_BACKEND=${VLLM_ATTENTION_BACKEND:-FLASH_ATTN} VLLM_USE_FLASHINFER_SAMPLER=0
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT=${OUT:-$HOME/sweeps/$(date +%Y%m%d-%H%M%S)}
BASE="http://127.0.0.1:$PORT"

fail() { echo "$*" >&2; exit 1; }
log() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$OUT/run.log"; }
manifest() { python3 "$HERE/sweep_manifest.py" "$@"; }

read -r -a shapes <<< "$SHAPES"
[[ ${#shapes[@]} -gt 0 ]] || fail "SHAPES must contain at least one prompt:output pair"
for shape in "${shapes[@]}"; do
  [[ $shape =~ ^[1-9][0-9]*:[1-9][0-9]*$ ]] || fail "Invalid shape: $shape (expected positive int:int)"
done
[[ $LEVELS =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || fail "LEVELS must be comma-separated positive integers"
batch_args=()
if [[ -n $MAX_BATCHED_TOKENS ]]; then
  [[ $MAX_BATCHED_TOKENS =~ ^[1-9][0-9]*$ ]] || fail "MAX_BATCHED_TOKENS must be a positive integer"
  batch_args=(--max-num-batched-tokens "$MAX_BATCHED_TOKENS")
fi
load_args=()
if [[ $STREAM_REQUESTS == 1 ]]; then
  load_args=(--stream)
fi
commit=$(git -C "$HERE" rev-parse HEAD) || fail "Could not identify the Git revision"
selector=${CUDA_VISIBLE_DEVICES:-0}
[[ $selector =~ ^([0-9]+|GPU-[[:xdigit:]-]+)$ ]] || fail "Select one GPU in CUDA_VISIBLE_DEVICES by index or GPU UUID"
limit=2048
if [[ -n ${SHARED_BASELINE_MIB:-} ]]; then  # Someone else's idle memory: docs/evidence/shared_gpu_amendment.md
  [[ $SHARED_BASELINE_MIB =~ ^[1-9][0-9]{2,4}$ ]] && (( SHARED_BASELINE_MIB > 954 && SHARED_BASELINE_MIB <= 24576 )) ||
    fail "SHARED_BASELINE_MIB must be a whole number from 955 to 24576"
  limit=$((SHARED_BASELINE_MIB + 400))
fi
if [[ ${FUNCTIONAL:-0} == 1 ]]; then
  [[ ${FORCE:-0} != 1 ]] || fail "FORCE=1 is refused in functional mode"
  [[ ${DRY_RUN:-0} != 1 && ! -v DRY_GPU_MEMORY_LIMIT_MIB ]] ||
    fail "FUNCTIONAL is incompatible with DRY_RUN=1 or DRY_GPU_MEMORY_LIMIT_MIB"
  min_free=${FUNC_MIN_FREE_MIB-90000}
  GPU_UTIL=${FUNC_GPU_UTIL-0.45}
  [[ $min_free =~ ^[1-9][0-9]{4,5}$ ]] && (( min_free >= 60000 && min_free <= 140000 )) ||
    fail "FUNC_MIN_FREE_MIB must be a whole number from 60000 to 140000"
  [[ $GPU_UTIL =~ ^0\.([34][0-9]*|5([0-4][0-9]*|50*)?)$ ]] ||
    fail "FUNC_GPU_UTIL must be a decimal from 0.30 to 0.55"
  [[ ${QUEUE_SERVER_ONLY:-0} == 1 && $OUT == */functional-*/server/start-* ]] ||
    fail "Use gpu_session.sh functional to run functional checks"
elif [[ ${DRY_RUN:-0} == 1 ]]; then
  limit=4096
  echo "DRY RUN: relaxed GPU memory limit 4096 MiB (co-tenant allowed, measurements not valid)" >&2
  if [[ -n ${DRY_GPU_MEMORY_LIMIT_MIB:-} ]]; then
    # Explicit, dry-run-only override. 24576 MiB keeps vLLM's 0.85 reservation inside a ~179 GiB card.
    { [[ $DRY_GPU_MEMORY_LIMIT_MIB =~ ^[0-9]+$ ]] && (( DRY_GPU_MEMORY_LIMIT_MIB >= 4096 && DRY_GPU_MEMORY_LIMIT_MIB <= 24576 )); } \
      || fail "DRY_GPU_MEMORY_LIMIT_MIB must be a whole number from 4096 to 24576"
    limit=$DRY_GPU_MEMORY_LIMIT_MIB
    echo "DRY RUN: memory limit RAISED to $limit MiB by DRY_GPU_MEMORY_LIMIT_MIB; a co-tenant holds that memory, measurements not valid" >&2
  fi
elif [[ -n ${DRY_GPU_MEMORY_LIMIT_MIB:-} ]]; then
  fail "DRY_GPU_MEMORY_LIMIT_MIB is only valid with DRY_RUN=1"
fi
gpu_deadline=$((SECONDS + 120))
if [[ ${FUNCTIONAL:-0} == 1 ]]; then
  identity=""
  for i in 1 2 3; do
    gpu=$(timeout 5 nvidia-smi -i "$selector" --query-gpu=index,uuid,memory.used,memory.total --format=csv,noheader,nounits) ||
      fail "GPU preflight query failed for $selector"
    gpu=${gpu//[[:space:]]/}
    [[ $gpu =~ ^([0-9]+),(GPU-[[:xdigit:]-]+),([0-9]+),([0-9]+)$ ]] ||
      fail "GPU preflight returned unexpected device data"
    export GPU_INDEX=${BASH_REMATCH[1]}
    gpu_uuid=${BASH_REMATCH[2]}
    (( 10#${BASH_REMATCH[4]} - 10#${BASH_REMATCH[3]} >= min_free )) ||
      fail "GPU gate failed: require at least $min_free MiB free"
    [[ ( -z $identity || $identity == "$GPU_INDEX,$gpu_uuid" ) &&
       ( $selector == "$GPU_INDEX" || $selector == "$gpu_uuid" ) ]] || fail "Unexpected GPU identity"
    identity=$GPU_INDEX,$gpu_uuid
    if (( i < 3 )); then sleep 5; fi
  done
else
while :; do
  gpu=$(nvidia-smi -i "$selector" --query-gpu=index,uuid,memory.used --format=csv,noheader,nounits) || fail "GPU preflight query failed for $selector"
  gpu=${gpu//[[:space:]]/}
  [[ $gpu =~ ^([0-9]+),(GPU-[[:xdigit:]-]+),([0-9]+)$ ]] || fail "GPU preflight returned unexpected device data"
  export GPU_INDEX=${BASH_REMATCH[1]}
  gpu_uuid=${BASH_REMATCH[2]}
  used=${BASH_REMATCH[3]}
  if (( used <= limit )) || [[ ${FORCE:-0} == 1 ]]; then break; fi
  remaining=$((gpu_deadline - SECONDS))
  (( remaining > 0 )) || fail "GPU still has $used MiB in use after 120 s (limit: $limit MiB). Set FORCE=1 to override."
  echo "GPU has $used MiB in use; waiting for release ($remaining s remaining)" >&2
  sleep "$((remaining < 5 ? remaining : 5))"
done
fi
if [[ $selector =~ ^[0-9]+$ ]]; then
  export CUDA_VISIBLE_DEVICES="$selector"
else
  export CUDA_VISIBLE_DEVICES="$GPU_INDEX"
fi

mkdir -p "$OUT" || fail "Cannot create $OUT"
mkdir "$OUT/.sweep.lock" || fail "Cannot acquire sweep lock in $OUT"
VPID=""
active_shape=""
cleanup() {
  local pid=$VPID
  VPID=""
  if [[ -n $pid ]] && kill -TERM -- "-$pid" 2>/dev/null; then
    sleep 5
    kill -KILL -- "-$pid" 2>/dev/null || true
  fi
  if [[ -n $pid ]]; then wait "$pid" 2>/dev/null || true; fi
}
on_exit() {
  if declare -F cleanup_gateway_acceptance >/dev/null; then
    cleanup_gateway_acceptance
  fi
  cleanup
  rmdir "$OUT/.sweep.lock"
}
on_interrupt() {
  trap "" INT TERM
  cleanup
  if [[ -n $active_shape ]]; then
    manifest record "$OUT" "$active_shape" "$LEVELS" "$MODEL" "$commit" "$tag" 130
  fi
  exit 130
}
trap on_exit EXIT
trap on_interrupt INT TERM

stamp=$(date +%Y%m%d-%H%M%S)-$$
alias="sweep-$stamp"
config="$OUT/config_$stamp.txt"
server_log="$OUT/vllm_$stamp.log"
(set -o noclobber; : > "$server_log") || fail "Cannot reserve $server_log"
(
  set -o noclobber
  {
    echo "model=$MODEL levels=$LEVELS shapes=$SHAPES duration=$DURATION warmup=$WARMUP"
    echo "max_num_seqs=$MAX_SEQS max_model_len=$MAX_LEN gpu_util=$GPU_UTIL backend=$VLLM_ATTENTION_BACKEND"
    echo "max_num_batched_tokens=${MAX_BATCHED_TOKENS:-server-default} stream_requests=$STREAM_REQUESTS"
    echo "git=$commit gpu_index=$GPU_INDEX gpu_uuid=$gpu_uuid"
    nvidia-smi -i "$gpu_uuid" --query-gpu=name,driver_version,memory.total --format=csv,noheader
  } > "$config"
) || fail "Cannot record $config"

verify_identity() {
  local current
  kill -0 "$VPID" 2>/dev/null || { echo "vLLM process $VPID exited" >&2; return 1; }
  manifest server "$BASE" "$alias" || { echo "Server identity check failed for $BASE" >&2; return 1; }
  current=$(nvidia-smi -i "$GPU_INDEX" --query-gpu=uuid --format=csv,noheader) || { echo "GPU identity query failed" >&2; return 1; }
  [[ ${current//[[:space:]]/} == "$gpu_uuid" ]] || { echo "GPU identity mismatch at index $GPU_INDEX" >&2; return 1; }
}

VLLM_API_KEY=${OPS_API_KEY:-} setsid vllm serve "$MODEL" --host 127.0.0.1 --port "$PORT" \
  --served-model-name "$MODEL" "$alias" --gpu-memory-utilization "$GPU_UTIL" \
  --max-model-len "$MAX_LEN" --max-num-seqs "$MAX_SEQS" --disable-uvicorn-access-log \
  "${batch_args[@]}" \
  >> "$server_log" 2>&1 &
VPID=$!
if [[ ${FUNCTIONAL:-0} == 1 ]]; then
  # Retain the worker identity before health is ready for supervised shutdown.
  if read -r stat < "/proc/$VPID/stat"; then
    read -ra fields <<< "${stat##*) }"
    read -r boot < /proc/sys/kernel/random/boot_id || fail "Cannot identify the vLLM worker"
    printf '%s\n' "$VPID" "$boot:${fields[19]}" > "$OUT/queue-server.worker.tmp" &&
      mv -- "$OUT/queue-server.worker.tmp" "$OUT/queue-server.worker" ||
      fail "Cannot record the vLLM worker identity"
  fi
fi
log "vLLM pid $VPID; waiting for /health"
ready=0
deadline=$((SECONDS + 1200))
while (( SECONDS < deadline )); do
  kill -0 "$VPID" 2>/dev/null || { tail -n 20 "$server_log" >&2; fail "vLLM exited during load"; }
  if curl -sf -m 5 "$BASE/health" >/dev/null; then
    ready=1
    break
  fi
  sleep 5
done
(( ready )) || fail "vLLM not healthy after 20 min"
verify_identity || fail "Sweep aborted"
log "vLLM ready"

if [[ ${QUEUE_SERVER_ONLY:-0} == 1 ]]; then
  (set -o noclobber; printf '%s\n' "$BASE" "$alias" "$VPID" "$GPU_INDEX" "$gpu_uuid" \
    "$server_log" "$MODEL" "$$" > "$OUT/queue-server.ready") || fail "Cannot publish server identity"
  while kill -0 "$VPID" 2>/dev/null; do sleep 2; done
  fail "Queued vLLM server exited"
fi

if [[ ${GATEWAY_ACCEPTANCE:-0} == 1 ]]; then
  source "$HERE/gateway_acceptance.sh" || fail "Cannot load gateway acceptance workload"
  run_gateway_acceptance
  exit $?
fi

for shape in "${shapes[@]}"; do
  p=${shape%:*}; o=${shape#*:}; tag="p${p}_o${o}"
  if manifest resume "$OUT" "$shape" "$LEVELS" "$MODEL" "$commit" "$tag"; then
    log "skip $tag (complete)"
    continue
  fi
  verify_identity || fail "Sweep aborted"
  active_shape=$shape
  log "shape $tag: prompt $p tokens, output $o tokens"
  points="$OUT/.points_${tag}_${stamp}.csv"
  python3 "$HERE/loadtest.py" --model "$MODEL" --base "$BASE" \
    --levels "$LEVELS" --prompt-len "$p" --max-tokens "$o" \
    --duration "$DURATION" --warmup "$WARMUP" --vllm-pid "$VPID" --vllm-log "$server_log" \
    --out "$points" "${load_args[@]}" | tee "$OUT/loadtest_${tag}.txt"
  code=${PIPESTATUS[0]}
  if ! verify_identity; then
    manifest record "$OUT" "$shape" "$LEVELS" "$MODEL" "$commit" "$tag" "$code" "$points" "server or GPU identity check failed"
    fail "Sweep aborted"
  fi
  manifest record "$OUT" "$shape" "$LEVELS" "$MODEL" "$commit" "$tag" "$code" "$points" \
    || fail "Cannot record results for $shape"
  active_shape=""
done

log "Sweep status for $OUT"
manifest summary "$OUT" "${shapes[@]}"
