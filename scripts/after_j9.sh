#!/usr/bin/env bash
# Everything that is left after J9, one test after the other: alignment, J6, J3, prefix sweep, fault scorecard, J4.
#   nohup setsid bash scripts/after_j9.sh > ~/after_j9.log 2>&1 < /dev/null &
# Run it from a clean clone of its own, with the ops venv active. It waits for our own jobs and for a quiet GPU, stops
# nothing and scores nothing. A test that stopped or was disturbed is repeated, at most three starts in all; a test with a
# valid result never is. To stop it: kill -TERM -- -PID, with the PID from the first line. That also stops our vLLM.
#
#   bash scripts/after_j9.sh [--out DIR] [--resume] j6 ...
# From scripts/holiday.sh: only these tests, one start each, on the version that is checked out. A test that has a valid
# result is not repeated. DIR/result.json says that all of them have one.
set -uo pipefail

{
out= tests=() tries=(1 2 3)
while (( $# )); do
  case $1 in
    --out) out=$(realpath -m "${2:?--out needs a folder}"); shift 2 ;;
    --resume) shift ;;
    *) tests+=("$1"); shift ;;
  esac
done
cd "$(dirname "$0")/.."
sweeps=$HOME/sweeps j4=${MODEL:-Qwen/Qwen3-30B-A3B-FP8} need=${QUIET_SAMPLES:-30} deadline=$((SECONDS + ${WAIT_HOURS:-120} * 3600))
if (( ${#tests[@]} )); then
  tries=(1) deadline=$((SECONDS + 900))  # holiday.sh has waited already, and it plans for one start.
else tests=(align j6 j3 prefix scorecard-gpu model); fi
unset MODEL FORCE DRY_RUN FUNCTIONAL
say() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
quiet() {  # Five minutes in a row, beside the known 15,324 MiB or on an empty GPU (docs/evidence/shared_gpu_amendment.md).
  local count=0 used busy
  while (( count < need )); do
    (( SECONDS < deadline )) || return 1
    used= busy=100
    IFS=', ' read -r used busy < <(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits) || true
    count=$((count + 1))
    if pgrep -f 'j9_after_fill|fill_cells|queue_open_loop|b200[./]f1_clean_sweep' >/dev/null || (( ${busy:-100} >= 5 )); then count=0
    elif (( ${used:-99999} <= 954 )); then unset SHARED_BASELINE_MIB
    elif (( used >= 14924 && used <= 15724 )); then export SHARED_BASELINE_MIB=15324
    else count=0; fi
    sleep "${SAMPLE_S:-10}"
  done
}
valid() {
  local folder
  case $1 in
    align) compgen -G "$sweeps/align-*/align_probe.json" ;;
    prefix | model) compgen -G "$sweeps/$1-*/result.json" ;;
    scorecard-gpu) compgen -G "$sweeps/scorecard-gpu-*/gpu.json" ;;
    j6) for folder in "$sweeps"/dgx-f3-coalitions-*/; do
          if [[ -s $folder/coalitions/f3_cases.jsonl ]] && grep -qs '"status": "completed"' "$folder/manifest.json"; then return 0; fi
        done; return 1 ;;
    j3) for folder in "$sweeps"/j3-*/; do
          if grep -qs '"status": "COMPLETE"' "$folder/f1_grid_manifest.json" && python3 scripts/gpu_alone.py "$folder"; then return 0; fi
        done; return 1 ;;
  esac > /dev/null 2>&1
}
start() {
  local commit
  commit=$(git rev-parse --short=7 HEAD)
  case $1 in
    align | prefix) bash scripts/run_probe.sh "$1" ;;
    model) MODEL=$j4 bash scripts/run_probe.sh model ;;
    j6) CASES=1 bash scripts/dgx_f3_coalitions.sh ;;
    j3) python3 -m forecast.j3 collect --gpu-index 0 --allocation "dgx-j3-$(date +%Y%m%d)" --out "$sweeps/j3-$commit" ;;
    scorecard-gpu) python3 -m stress.scorecard_gpu --out "$sweeps/scorecard-gpu-$commit" ;;
  esac
}

say "PID $$"
command -v vllm >/dev/null || { say "STOP: vllm is not on PATH; run: source ~/venvs/ops/bin/activate"; exit 1; }
ulimit -n 65536 2>/dev/null || ulimit -n "$(ulimit -Hn)"
summary=() missing=0
for test in "${tests[@]}"; do
  if [[ $test == model ]] && ! compgen -G "${HF_HOME:-$HOME/hf}/hub/models--${j4/\//--}/snapshots/*/config.json" >/dev/null; then
    summary+=("model: skipped, the weights of $j4 are not here") missing=1; continue
  fi
  for try in "${tries[@]}"; do
    if valid "$test"; then break; fi
    say "$test: waiting for a quiet GPU"
    quiet || { say "$test: gave up waiting"; break; }
    for folder in "$sweeps/$test"-*/; do  # Left from a start without a valid result. The new one needs the name.
      if [[ -d $folder ]]; then mv "$folder" "$sweeps/stopped-$(date +%m%d-%H%M%S)-$try-$(basename "$folder")"; fi
    done
    (( ${#tries[@]} == 1 )) || git pull -q --ff-only || say "git pull failed, going on with $(git rev-parse --short=7 HEAD)"
    say "$test: start $try"
    start "$test" || say "$test: ended with exit code $?"
  done
  if valid "$test"; then summary+=("$test: has a result"); else summary+=("$test: NO valid result") missing=1; fi
done
say "done; nothing was scored"
printf '  %s\n' "${summary[@]}"
if [[ -n $out ]]; then (( ! missing )) && echo '{"scored": false}' > "$out/result.json"; exit; fi
exit 0
}
