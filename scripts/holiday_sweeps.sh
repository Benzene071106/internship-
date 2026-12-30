#!/usr/bin/env bash
# One round of J11 (tier J, docs/evidence/j11_prereg.md). When every cell of it is settled, one round of J10 (tier I,
# docs/evidence/f2_light_prereg.md), if the alignment probe has a result and did not refute the slow steps.
#   bash scripts/holiday_sweeps.sh [--out DIR] [--resume] [--j9 | --j12]
# With --j9 it does J9 instead (tier H, docs/evidence/f2_new_shapes_prereg.md), in case its own queue did not measure it.
# With --j12 it does J12 instead (tier K, docs/evidence/f2_v5_prereg.md).
# Exit code: 0 nothing is left to do, 3 call it again, 4 no more time before END_BY or stopped by ~/holiday.stop,
# 1 something needs a person. Run it from a clean clone of main, with the ops venv active.
#
# A round waits for our other jobs and for a quiet GPU, then measures at most ROUND_CELLS cells that are still missing, and
# only as many as fit before END_BY. Between rounds it looks again whether somebody needs the GPU. Cells that a visitor
# disturbed or a stop cut off are missing again. It stops nothing of others and scores nothing. SIGTERM ends it and our vLLM.
# With --out it writes DIR/result.json when it exits with 0. --resume changes nothing: every call goes on where the last one stopped.
set -uo pipefail

out= jobs=(j11:J j10:I)
while (( $# )); do
  case $1 in
    --out) out=$(realpath -m "${2:?--out needs a folder}"); shift 2 ;;
    --resume) shift ;;
    --j9) jobs=(j9:H); shift ;;
    --j12) jobs=(j12:K); shift ;;
    *) echo "unknown argument $1"; exit 1 ;;
  esac
done
cd "$(dirname "$0")/.."
sweeps=$HOME/sweeps need=${QUIET_SAMPLES:-30} end=$(date -d "${END_BY:-2026-12-27 19:00 +0530}" +%s) broken=0 settled=()
unset FORCE DRY_RUN SHARED_BASELINE_MIB
shopt -s nullglob
say() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
fits() { echo $(( (end - $(date +%s) - 900) / 390 )); }  # 15 minutes for the start, 6.5 minutes for a cell
quiet() {  # Five minutes in a row, beside the known 15,324 MiB or on an empty GPU (docs/evidence/shared_gpu_amendment.md).
  local count=0 used busy
  while (( count < need )); do
    [[ ! -e $HOME/holiday.stop ]] && (( $(fits) > 0 )) || return 1
    used= busy=
    IFS=', ' read -r used busy < <(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits) || true
    count=$((count + 1))
    if pgrep -f 'after_j9|j9_after_fill|fill_cells|queue_open_loop|b200[./]f1_clean_sweep' >/dev/null || (( ${busy:-100} >= 5 )); then count=0
    elif (( ${used:-99999} <= 954 )); then unset SHARED_BASELINE_MIB
    elif (( used >= 14924 && used <= 15724 )); then export SHARED_BASELINE_MIB=15324
    else count=0; fi
    sleep "${SAMPLE_S:-10}"
  done
}

command -v vllm >/dev/null || { say "STOP: vllm is not on PATH; run: source ~/venvs/ops/bin/activate"; exit 1; }
ulimit -n 65536 2>/dev/null || (( $(ulimit -n) >= 8192 )) || { say "STOP: too few open files allowed: $(ulimit -n)"; exit 1; }
for job in "${jobs[@]}"; do
  name=${job%:*} tier=${job#*:} runs=() fill=()
  if [[ $name == j10 ]] && ! cat /dev/null "$sweeps"/align-*/align_probe.json | grep -Eq '"verdict": "(CONFIRMED|MIXED)"'; then
    say "j10: skipped, no alignment result says that unaligned steps are slower"
    settled+=("\"j10\": \"skipped\"")
    continue
  fi
  for run in "$sweeps"/{,fill-}"$name"-*; do
    # A run that ended before its first cell has nothing to give.
    if grep -q kv_cache_tokens "$run/f1_grid_manifest.json" 2>/dev/null; then runs+=("$run"); fi
  done
  if (( ${#runs[@]} )); then
    code=0; python3 -m b200.clean_cells "${runs[@]}" || code=$?
    if (( code == 0 )); then say "$name: every cell is settled"; settled+=("\"$name\": \"every cell is settled\""); continue; fi
    if (( code != 3 )); then say "$name: needs a person, see above"; broken=1; continue; fi
    fill=(--fill "${runs[@]}")
  fi
  say "$name: waiting for a quiet GPU"
  quiet || { say "$name: no round started: stopped, or too late for one more cell"; exit 4; }
  cells=$(fits) most=${ROUND_CELLS:-30}
  (( cells <= most )) || cells=$most
  (( cells > 0 )) || { say "$name: too late for one more cell"; exit 4; }
  say "$name: a round of at most $cells cells"
  python3 -m b200.f1_clean_sweep --tier "$tier" --gpu-index 0 --port 8000 --max-seqs 2048 --max-cells "$cells" \
    --allocation "dgx-$name-$(date +%Y%m%d)" --out "$sweeps/$name-$(date +%m%d-%H%M%S)" "${fill[@]}" &
  child=$!
  trap 'say "stopping our sweep"; kill -TERM "$child" 2>/dev/null; wait "$child"; exit 143' TERM INT
  wait "$child"
  say "$name: the round ended with exit code $?; nothing was scored"
  exit 3
done
(( broken == 0 )) || exit 1
if [[ -n $out ]]; then
  mkdir -p "$out" && (IFS=,; printf '{%s, "scored": false}\n' "${settled[*]}") > "$out/result.json" || exit 1
fi
