#!/usr/bin/env bash
# B200 smoke test: serve Qwen/Qwen3-32B-FP8 (fallback Qwen/Qwen3-14B) with vLLM,
# log memory while it loads, run a 4-level load test, print where the knee is.
#
# Run inside tmux/screen, or:  nohup bash smoke_test.sh > smoke.out 2>&1 &
#
# Settings (override like:  LEVELS=16,32,64 bash smoke_test.sh)
#   PRIMARY, FALLBACK   model ids
#   RUN_BOTH=1          run the fallback too, even if the primary works (to compare knees)
#   LEVELS              concurrency levels           (default 16,64,128,256)
#   DURATION, WARMUP    seconds per level            (default 60, 15)
#   LOAD_TIMEOUT        seconds to wait for vLLM     (default 2400, covers the download)
#   FORCE=1             run even if the GPU already has memory in use
set -uo pipefail

PRIMARY=${PRIMARY:-Qwen/Qwen3-32B-FP8}
FALLBACK=${FALLBACK:-Qwen/Qwen3-14B}
RUN_BOTH=${RUN_BOTH:-0}
PORT=${PORT:-8000}
LEVELS=${LEVELS:-16,64,128,256}
DURATION=${DURATION:-60}
WARMUP=${WARMUP:-15}
LOAD_TIMEOUT=${LOAD_TIMEOUT:-2400}
GPU_UTIL=${GPU_UTIL:-0.85}
MAX_LEN=${MAX_LEN:-4096}
MAX_SEQS=${MAX_SEQS:-256}
export VLLM_ATTENTION_BACKEND=${VLLM_ATTENTION_BACKEND:-FLASH_ATTN} VLLM_USE_FLASHINFER_SAMPLER=0
export HF_HOME=${HF_HOME:-$HOME/hf}
OUT=${OUT:-$HOME/ops-smoke/$(date +%Y%m%d-%H%M%S)}
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$OUT" "$HF_HOME"
REPORT="$OUT/SUMMARY.md"

say() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$OUT/run.log"; }

# ---------- memory sources (cgroup v2, then v1, then free) ----------
if [ -f /sys/fs/cgroup/memory.current ]; then
  MEM_CUR=/sys/fs/cgroup/memory.current; MEM_MAX_FILE=/sys/fs/cgroup/memory.max
elif [ -f /sys/fs/cgroup/memory/memory.usage_in_bytes ]; then
  MEM_CUR=/sys/fs/cgroup/memory/memory.usage_in_bytes; MEM_MAX_FILE=/sys/fs/cgroup/memory/memory.limit_in_bytes
else
  MEM_CUR=""; MEM_MAX_FILE=""
fi
mem_now() {
  if [ -n "$MEM_CUR" ]; then cat "$MEM_CUR"; else free -b | awk '/Mem:/{print $3}'; fi
}
mem_limit() {
  if [ -n "$MEM_MAX_FILE" ]; then cat "$MEM_MAX_FILE"; else free -b | awk '/Mem:/{print $2}'; fi
}
memlog() {  # $1 = csv file; writes epoch,bytes every second until killed
  echo "epoch,bytes" > "$1"
  while true; do echo "$(date +%s),$(mem_now)" >> "$1"; sleep 1; done
}
gb() { awk -v b="$1" 'BEGIN{ if (b ~ /max/ || b+0 > 1e15) print "unlimited"; else printf "%.1f GB", b/1e9 }'; }

# ---------- CPU pinning: use the cores this container is actually allowed ----------
read -r SERVE_CPUS CLIENT_CPU <<<"$(python3 - <<'EOF'
import os
c = sorted(os.sched_getaffinity(0))
n = len(c)
try:
    import subprocess
    n = int(subprocess.check_output(["nproc"]).strip())
except Exception:
    pass
# More cores visible than the CPU quota (nproc) means a time quota, not
# dedicated cores: pinning would land on shared cores, so skip it.
if len(c) > n:
    print("NONE NONE")
elif len(c) >= 3:
    print(",".join(map(str, c[:-2])), c[-2])
else:
    print(",".join(map(str, c)), c[-1])
EOF
)"
if [ "$SERVE_CPUS" != NONE ] && command -v taskset >/dev/null; then
  PIN_SERVE="taskset -c $SERVE_CPUS"; PIN_CLIENT="taskset -c $CLIENT_CPU"
else
  PIN_SERVE=""; PIN_CLIENT=""
fi

# ---------- preflight ----------
say "Output folder: $OUT"
{
  echo "# B200 smoke test — $(date '+%Y-%m-%d %H:%M')"
  echo
  echo "## Machine"
  echo
  echo '```'
  command -v nvidia-smi >/dev/null && nvidia-smi --query-gpu=name,memory.total,memory.used,utilization.gpu,driver_version --format=csv 2>&1
  echo "CPUs allowed: $(python3 -c 'import os;print(sorted(os.sched_getaffinity(0)))')"
  echo "RAM limit: $(gb "$(mem_limit)")   RAM in use now: $(gb "$(mem_now)")"
  echo "Python: $(python3 --version 2>&1)"
  echo "vLLM: $(python3 -c 'import vllm;print(vllm.__version__)' 2>&1 | tail -1)"
  echo "Pinning: ${PIN_SERVE:+vLLM on [$SERVE_CPUS], client on [$CLIENT_CPU]}${PIN_SERVE:-off (CPU quota on shared cores)}"
  echo '```'
} >> "$REPORT"
cat "$REPORT"

python3 -c "import vllm" 2>/dev/null || { say "vLLM is not installed in this Python. Activate your venv first."; exit 1; }
python3 -c "import aiohttp" 2>/dev/null || { say "Missing aiohttp: pip install aiohttp psutil nvidia-ml-py"; exit 1; }

USED_MB=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ')
if [ -n "${USED_MB:-}" ] && [ "$USED_MB" -gt 2048 ] && [ "${FORCE:-0}" != 1 ]; then
  say "GPU already has ${USED_MB} MiB in use — someone else may be on it. Results would be wrong. Set FORCE=1 to run anyway."
  exit 1
fi

# ---------- one model ----------
VPID=""; MEMPID=""
cleanup() {
  [ -n "$VPID" ] && kill -TERM -- "-$VPID" 2>/dev/null; sleep 3; [ -n "$VPID" ] && kill -KILL -- "-$VPID" 2>/dev/null
  [ -n "$MEMPID" ] && kill "$MEMPID" 2>/dev/null
  VPID=""; MEMPID=""
}
trap cleanup EXIT INT TERM

run_model() {  # $1 model, $2 tag ; returns 0 if the load test ran
  local model="$1" tag="$2" t0 waited code
  say "=== $model ==="
  memlog "$OUT/mem_$tag.csv" & MEMPID=$!
  t0=$(date +%s)
  # setsid -> own process group, so cleanup kills vLLM and all its workers
  setsid $PIN_SERVE vllm serve "$model" \
      --port "$PORT" --gpu-memory-utilization "$GPU_UTIL" \
      --max-model-len "$MAX_LEN" --max-num-seqs "$MAX_SEQS" \
      --disable-uvicorn-access-log \
      > "$OUT/vllm_$tag.log" 2>&1 &
  VPID=$!
  say "vLLM pid $VPID, waiting for /health (download + load, up to ${LOAD_TIMEOUT}s) ..."
  while true; do
    if curl -sf "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then break; fi
    if ! kill -0 "$VPID" 2>/dev/null; then
      wait "$VPID"; code=$?
      say "vLLM exited during load (exit code $code). Last log lines:"
      tail -n 15 "$OUT/vllm_$tag.log" | tee -a "$OUT/run.log"
      [ "$code" = 137 ] && say "Exit 137 = killed, usually out of system RAM."
      kill "$MEMPID" 2>/dev/null; MEMPID=""; VPID=""
      return 1
    fi
    waited=$(( $(date +%s) - t0 ))
    if [ "$waited" -ge "$LOAD_TIMEOUT" ]; then say "Timed out waiting for vLLM."; cleanup; return 1; fi
    sleep 5
  done
  local load_s=$(( $(date +%s) - t0 ))
  local peak; peak=$(awk -F, 'NR>1 && $2>m{m=$2} END{print m+0}' "$OUT/mem_$tag.csv")
  say "Ready after ${load_s}s. Peak RAM while loading: $(gb "$peak") of $(gb "$(mem_limit)")."

  say "Smoke request ..."
  if ! curl -sf "http://127.0.0.1:$PORT/v1/completions" -H 'Content-Type: application/json' \
       -d "{\"model\":\"$model\",\"prompt\":\"Say OK.\",\"max_tokens\":8}" > "$OUT/smoke_$tag.json"; then
    say "Smoke request failed."; cleanup; return 1
  fi

  $PIN_CLIENT python3 "$HERE/loadtest.py" --model "$model" --base "http://127.0.0.1:$PORT" \
      --levels "$LEVELS" --duration "$DURATION" --warmup "$WARMUP" \
      --vllm-pid "$VPID" --out "$OUT/points_$tag.csv" | tee "$OUT/loadtest_$tag.txt"

  peak=$(awk -F, 'NR>1 && $2>m{m=$2} END{print m+0}' "$OUT/mem_$tag.csv")
  {
    echo
    echo "## $model"
    echo
    echo "- Load time: ${load_s}s · peak RAM (whole run): $(gb "$peak") of $(gb "$(mem_limit)")"
    echo
    sed -n '/^| concurrency/,$p' "$OUT/loadtest_$tag.txt"
  } >> "$REPORT"
  cleanup
  sleep 10   # let the GPU memory free up before the next model
  return 0
}

# ---------- run ----------
ok_primary=0
run_model "$PRIMARY" primary && ok_primary=1
if [ "$ok_primary" = 0 ]; then
  say "Primary failed — trying fallback $FALLBACK"
  run_model "$FALLBACK" fallback || say "Fallback failed too. Check $OUT/vllm_fallback.log"
elif [ "$RUN_BOTH" = 1 ]; then
  run_model "$FALLBACK" fallback
fi

say "Done. Report: $REPORT"
echo
cat "$REPORT"
