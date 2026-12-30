#!/usr/bin/env bash
# Start vLLM with the second model on a quiet GPU 0 and run scripts/second_model.py on it. Plan: docs/evidence/second_model_repeat_prereg.md
#   bash scripts/second_model.sh [--quick] --out DIR [--resume]       # 2 hours, with --quick 75 minutes; the ops venv must be active
# It stops itself when someone else comes to the GPU or ~/holiday.stop appears, and prints PAUSED. Call it again with --resume.
# It stops only its own processes. Exit code: 0 if DIR/result.json is there, else 1.
set -uo pipefail

out= resume=() quick=()
while (( $# )); do
  case $1 in
    --out) out=$(realpath -m "${2:?--out needs a folder}"); shift 2 ;;
    --resume) resume=(--resume); shift ;;
    --quick) quick=(--quick); shift ;;  # docs/evidence/quick_calibration_prereg.md
    *) echo "unknown argument $1"; exit 1 ;;
  esac
done
[[ -n $out ]] || { echo "--out is needed"; exit 1; }
cd "$(dirname "$0")/.."
model=Qwen/Qwen3-30B-A3B-FP8
unset FORCE DRY_RUN FUNCTIONAL SHARED_BASELINE_MIB
say() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
memory() {  # One empty answer of nvidia-smi is not a visitor.
  local used
  used=$(nvidia-smi -i 0 --query-gpu=memory.used --format=csv,noheader,nounits)
  [[ -n $used ]] || { sleep 0.5; used=$(nvidia-smi -i 0 --query-gpu=memory.used --format=csv,noheader,nounits); }
  echo "$used"
}
compgen -G "${HF_HOME:-$HOME/hf}/hub/models--${model/\//--}/snapshots/*/config.json" >/dev/null || { say "STOP: the weights of $model are not here"; exit 1; }
command -v vllm >/dev/null || { say "STOP: vllm is not on PATH; run: source ~/venvs/ops/bin/activate"; exit 1; }
ulimit -n 65536 2>/dev/null || ulimit -n "$(ulimit -Hn)"
for _ in 1 2 3; do
  used= busy=
  IFS=', ' read -r used busy < <(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits) || true
  if (( ${busy:-100} < 5 && ${used:-99999} <= 954 )); then unset SHARED_BASELINE_MIB
  elif (( ${busy:-100} < 5 && ${used:-0} >= 14924 && ${used:-0} <= 15724 )); then export SHARED_BASELINE_MIB=15324  # docs/evidence/shared_gpu_amendment.md
  else say "PAUSED: the GPU is in use (${used:-?} MiB, ${busy:-?}%)"; exit 1; fi
  sleep "${SAMPLE_S:-5}"
done

launcher= child=
stop_all() {
  if [[ -n $child ]]; then kill -TERM "$child" 2>/dev/null; wait "$child" 2>/dev/null; child=; fi
  if [[ -n $launcher ]]; then kill -TERM "$launcher" 2>/dev/null; wait "$launcher" 2>/dev/null; launcher=; fi
}
trap stop_all EXIT
trap 'exit 143' TERM INT
mkdir -p "$out"
try=$(date +%m%d-%H%M%S)
CUDA_VISIBLE_DEVICES=0 HF_HUB_OFFLINE=1 OUT=$out/server-$try MODEL=$model MAX_SEQS=2048 QUEUE_SERVER_ONLY=1 \
  bash b200/full_sweep.sh > "$out/launcher-$try.log" 2>&1 &
launcher=$!
deadline=$((SECONDS + 1500))
until [[ -s $out/server-$try/queue-server.ready ]]; do
  [[ ! -e $HOME/holiday.stop ]] || { say "PAUSED by ~/holiday.stop"; exit 1; }
  kill -0 "$launcher" 2>/dev/null && (( SECONDS < deadline )) || { say "STOP: vLLM did not start, see launcher-$try.log"; exit 1; }
  sleep 1
done
mapfile -t server < "$out/server-$try/queue-server.ready"  # URL, alias, PID, GPU index, GPU UUID, log, ...
level=$(memory) grown= why=
python3 scripts/second_model.py --base "${server[0]}" --model "$model" --vllm-log "${server[5]}" --out "$out" "${quick[@]}" "${resume[@]}" &
child=$!
while kill -0 "$child" 2>/dev/null; do
  now=$(memory); echo "$(date +%s) $now" >> "$out/gpu-memory.txt"
  # Our own vLLM takes some hundred MiB more at its first load (scripts/gpu_alone.py). That may happen once.
  if [[ -z $grown ]] && (( ${now:-0} > level + 400 && ${now:-0} <= level + 800 )); then grown=1 level=$now; fi
  if (( ${now:-0} < level - 400 || ${now:-0} > level + 400 )); then
    date +%s >> "$out/disturbed"  # second_model.py drops what ended in the last seconds before this time.
    why="someone else came (${now:-?} MiB, not $level)"; break
  fi
  [[ ! -e $HOME/holiday.stop ]] || { why="~/holiday.stop"; break; }
  sleep "${WATCH_S:-5}"
done
if [[ -n $why ]]; then stop_all; rm -f "$out/result.json"; say "PAUSED: $why"; exit 1; fi
wait "$child"; code=$?; child=
say "ended with exit code $code"
exit "$code"
