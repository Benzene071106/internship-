#!/usr/bin/env bash
# Stage 0 full sweep on the B200: one vLLM server, every request shape x every load level.
# Resumable: re-run with the same OUT and finished shapes are skipped.
#
#   tmux new -d -s sweep 'source ~/venvs/ops/bin/activate; bash ~/internship-/b200/full_sweep.sh 2>&1 | tee ~/sweep.out'
#
# Settings (env vars): MODEL, LEVELS, SHAPES ("prompt:output" pairs), DURATION, WARMUP,
# MAX_SEQS, MAX_LEN, GPU_UTIL, PORT, OUT, FORCE=1 (run even if the GPU is in use)
set -uo pipefail

MODEL=${MODEL:-Qwen/Qwen3-32B-FP8}
LEVELS=${LEVELS:-16,32,64,128,192,256,384,512}
SHAPES=${SHAPES:-"256:64 256:512 2048:64 2048:512"}
DURATION=${DURATION:-240}
WARMUP=${WARMUP:-30}
MAX_SEQS=${MAX_SEQS:-512}
MAX_LEN=${MAX_LEN:-4096}
GPU_UTIL=${GPU_UTIL:-0.85}
PORT=${PORT:-8000}
export HF_HOME=${HF_HOME:-$HOME/hf}
export VLLM_ATTENTION_BACKEND=${VLLM_ATTENTION_BACKEND:-FLASH_ATTN} VLLM_USE_FLASHINFER_SAMPLER=0
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT=${OUT:-$HOME/sweeps/$(date +%Y%m%d-%H%M%S)}
mkdir -p "$OUT"

log() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$OUT/run.log"; }

used=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1 | tr -d ' ')
if [ "${used:-0}" -gt 2048 ] && [ "${FORCE:-0}" != 1 ]; then
  log "GPU already has ${used} MiB in use; results would be wrong. Set FORCE=1 to override."
  exit 1
fi

{
  echo "model=$MODEL levels=$LEVELS shapes=$SHAPES duration=$DURATION warmup=$WARMUP"
  echo "max_num_seqs=$MAX_SEQS max_model_len=$MAX_LEN gpu_util=$GPU_UTIL backend=$VLLM_ATTENTION_BACKEND"
  echo "vllm=$(python3 -c 'import vllm;print(vllm.__version__)' 2>/dev/null | tail -1)"
  echo "git=$(git -C "$HERE" rev-parse --short HEAD 2>/dev/null)"
  nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader
} > "$OUT/config.txt"

VPID=""
cleanup() { [ -n "$VPID" ] && { kill -TERM -- "-$VPID" 2>/dev/null; sleep 5; kill -KILL -- "-$VPID" 2>/dev/null; }; }
trap cleanup EXIT INT TERM

setsid vllm serve "$MODEL" --port "$PORT" --gpu-memory-utilization "$GPU_UTIL" \
  --max-model-len "$MAX_LEN" --max-num-seqs "$MAX_SEQS" --disable-uvicorn-access-log \
  > "$OUT/vllm.log" 2>&1 &
VPID=$!
log "vLLM pid $VPID; waiting for /health"
for _ in $(seq 1 240); do
  curl -sf "http://127.0.0.1:$PORT/health" >/dev/null && break
  kill -0 "$VPID" 2>/dev/null || { log "vLLM exited during load"; tail -n 20 "$OUT/vllm.log"; exit 1; }
  sleep 5
done
curl -sf "http://127.0.0.1:$PORT/health" >/dev/null || { log "vLLM not healthy after 20 min"; exit 1; }
log "vLLM ready"

for shape in $SHAPES; do
  p=${shape%%:*}; o=${shape##*:}; tag="p${p}_o${o}"
  if [ -s "$OUT/points_${tag}.csv" ]; then log "skip $tag (done)"; continue; fi
  log "shape $tag: prompt $p tokens, output $o tokens"
  python3 "$HERE/loadtest.py" --model "$MODEL" --base "http://127.0.0.1:$PORT" \
    --levels "$LEVELS" --prompt-len "$p" --max-tokens "$o" \
    --duration "$DURATION" --warmup "$WARMUP" --vllm-pid "$VPID" \
    --out "$OUT/points_${tag}.csv" | tee "$OUT/loadtest_${tag}.txt"
done
log "SWEEP_DONE $OUT"
