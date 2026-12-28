#!/usr/bin/env bash
# The tests of the holiday weekend, one after the other (docs/holiday_tests.md). ~/holiday_slot.sh on the DGX starts it.
# Before every step it asks GitHub: it goes on only while the tag holiday-approved is on the newest main, and it takes
# that version. So a test can be added or repaired without a login. It scores nothing and repeats no finished test.
# To stop it: touch ~/holiday.stop. A running test then ends within seconds, and our vLLM with it.
set -uo pipefail

{
cd "$(dirname "$0")/.."
model=Qwen/Qwen3-32B-FP8 sweeps=$HOME/sweeps need=${QUIET_SAMPLES:-30} pause=${SAMPLE_S:-10}
end=${END:-1798597800}                # 30 December 2026, 08:00 IST
night=${NIGHT:-1798468200 1798497000} # the second worst case may start from 28 December 20:00 to 29 December 04:00 IST
unset FORCE DRY_RUN FUNCTIONAL MODEL
ulimit -n 65536 2>/dev/null || ulimit -n "$(ulimit -Hn)"  # With 1,024, both F3 tests lost requests on 26 and 27 December.
export HF_HUB_OFFLINE=1  # The weights are here. On 25 December vLLM asked for a file list, without internet, and died.
say() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }

# Wait until main carries the approval, then run that version. Without an answer from GitHub, a version that had the approval
# before goes on: on 25 December the college had no internet for 18 hours.
gate() {
  local main tag told=
  while :; do
    [[ ! -e $HOME/holiday.stop ]] || { say "stopped by ~/holiday.stop"; exit 0; }
    (( $(date +%s) < end )) || { say "the time is over"; exit 0; }
    main=$(git ls-remote origin refs/heads/main | cut -f1)
    tag=$(git ls-remote origin refs/tags/holiday-approved 'refs/tags/holiday-approved^{}' | tail -1 | cut -f1)
    if [[ -n $main && $main == "$tag" ]]; then echo "$main" > "$HOME/holiday.approved"; break; fi
    if [[ -z $main && $(git rev-parse HEAD) == "$(cat "$HOME/holiday.approved" 2>/dev/null)" ]]; then say "no answer from GitHub, going on with the approved version"; return; fi
    [[ -n $told ]] || say "waiting for the tag holiday-approved on the newest main"
    told=1
    sleep "${POLL_S:-60}"
  done
  if [[ $(git rev-parse HEAD) != "$main" ]]; then
    git pull -q --ff-only || { say "git pull failed"; sleep "${POLL_S:-60}"; }
    exec bash scripts/holiday.sh
  fi
}
tries() { cat "$1" 2>/dev/null | grep -c "$(git rev-parse HEAD)"; }  # lines of this version, 0 without the file
memory() {  # One empty answer of nvidia-smi is not a visitor, two in a row stop the test.
  local used try
  for try in 1 2; do
    used=$(nvidia-smi -i 0 --query-gpu=memory.used --format=csv,noheader,nounits)
    [[ -z $used ]] || break
    sleep 0.5
  done
  echo "$used"
}
quiet() {  # Five minutes in a row, beside the known 15,324 MiB or on an empty GPU (docs/evidence/shared_gpu_amendment.md).
  local count=0 used busy
  while (( count < need )); do
    [[ ! -e $HOME/holiday.stop ]] && (( $(date +%s) < end )) || return 1
    used= busy=100
    IFS=', ' read -r used busy < <(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits) || true
    count=$((count + 1))
    if (( ${busy:-100} >= 5 )); then count=0
    elif (( ${used:-99999} <= 954 )); then unset SHARED_BASELINE_MIB
    elif (( used >= 14924 && used <= 15724 )); then export SHARED_BASELINE_MIB=15324
    else count=0; fi
    sleep "$pause"
  done
}
launcher= child= code=
stop_all() {
  if [[ -n $child ]]; then kill -TERM -- "-$child" 2>/dev/null; wait "$child" 2>/dev/null; child=; fi
  if [[ -n $launcher ]]; then kill -TERM "$launcher" 2>/dev/null; wait "$launcher" 2>/dev/null; launcher=; fi
}
trap stop_all EXIT
trap 'exit 143' TERM INT

run() {  # name, max_num_seqs, minutes, command. Leaves result.json in the folder of the test if it was measured to the end.
  local out=$sweeps/holiday-$1 seqs=$2 limit=$((SECONDS + 2 * 60 * $3 + 1500)) level= grown= now server=() args command
  read -ra command <<< "$4"
  mkdir -p "$out"
  args=(--out "$out")
  [[ ! -s $out/starts ]] || args+=(--resume)
  date +%s >> "$out/starts"
  local try; try=$(wc -l < "$out/starts")
  if (( seqs )); then
    CUDA_VISIBLE_DEVICES=0 HF_HUB_OFFLINE=1 OUT=$out/server-$try MODEL=$model MAX_SEQS=$seqs QUEUE_SERVER_ONLY=1 \
      bash b200/full_sweep.sh > "$out/launcher-$try.log" 2>&1 &
    launcher=$!
    until [[ -s $out/server-$try/queue-server.ready ]]; do
      kill -0 "$launcher" 2>/dev/null && (( SECONDS < limit )) && [[ ! -e $HOME/holiday.stop ]] || { say "$1: vLLM did not start, see launcher-$try.log"; stop_all; return; }
      sleep 1
    done
    mapfile -t server < "$out/server-$try/queue-server.ready"  # URL, alias, PID, GPU index, GPU UUID, log, ...
    args+=(--base "${server[0]}" --model "$model" --pid "${server[2]}" --vllm-log "${server[5]}")
    level=$(memory)
  fi
  APPROVED_COMMIT=$(git rev-parse HEAD) setsid "${command[@]}" "${args[@]}" > "$out/run-$try.log" 2>&1 &
  child=$!
  while kill -0 "$child" 2>/dev/null; do
    if [[ -n $level ]]; then
      now=$(memory); echo "$(date +%s) $now" >> "$out/gpu-memory.txt"
      # Our own vLLM takes 616 MiB more at its first load (scripts/gpu_alone.py). That may happen once.
      if [[ -z $grown ]] && (( ${now:-0} > level + 400 && ${now:-0} <= level + 800 )); then grown=1 level=$now; fi
      if (( ${now:-0} < level - 400 || ${now:-0} > level + 400 )); then
        # What was measured in the last seconds before this time may be disturbed too.
        date +%s >> "$out/disturbed"; touch "$out/visitor"; rm -f "$out/result.json"; say "$1: someone else came (${now:-?} MiB, not $level), stopping"; break
      fi
    fi
    [[ ! -e $HOME/holiday.stop ]] || { say "$1: stopped by ~/holiday.stop"; break; }
    (( SECONDS < limit )) || { say "$1: took too long"; break; }
    sleep "${WATCH_S:-5}"
  done
  code=143
  if ! kill -0 "$child" 2>/dev/null; then wait "$child"; code=$?; fi
  stop_all
}

say "version $(git rev-parse --short=7 HEAD), PID $$"
gate
while IFS='|' read -r name seqs minutes command <&3; do
  [[ $name && $name != \#* ]] || continue
  out=$sweeps/holiday-$name
  now=$(date +%s) from=${night% *} until=${night#* }
  if [[ -s $out/result.json ]]; then continue; fi
  if (( $(tries "$out/failed") >= 3 )); then continue; fi  # A repaired version may try again.
  if (( $(tries "$out/rounds") >= 20 )); then continue; fi
  room=$minutes END_BY=@$end
  if (( now < from )); then END_BY=@$((from - 3600)); fi
  if [[ $command == *holiday_sweeps* ]]; then export END_BY; room=65; fi  # It measures only what fits before END_BY.
  if [[ $command == *long_soak* ]]; then export END_BY; fi  # It ends itself in time.
  if [[ $name == worst* ]]; then (( now >= from && now < until )) || continue
  elif (( now < from && now + (room + 25) * 60 > from )); then continue; fi  # It would run into the worst case.
  # The security check runs in functional mode, which ends at 17:30 IST.
  if [[ $name == security* ]] && (( (now + 19800) % 86400 >= 57600 )); then continue; fi
  say "$name: waiting for a quiet GPU"
  quiet || break
  gate
  if [[ $name == worst* ]] && (( $(date +%s) >= until )); then continue; fi
  say "$name: start"
  run "$name" "$seqs" "$minutes" "$command" 3<&-
  log=$out/run-$(wc -l < "$out/starts").log
  if [[ -s $out/result.json ]]; then say "$name: measured"
  elif (( code == 3 || code == 4 )); then say "$name: a round has ended, the next one follows"; git rev-parse HEAD >> "$out/rounds"
  elif [[ -e $out/visitor ]] || grep -qs PAUSED "$log"; then say "$name: goes on when the GPU is quiet again"
  elif grep -qs INVALID "$log"; then say "$name: INVALID, not repeated"; for _ in 1 2 3; do git rev-parse HEAD; done >> "$out/failed"
  else say "$name: no result, see $log"; git rev-parse HEAD >> "$out/failed"; fi
  rm -f "$out/visitor"
  exec bash scripts/holiday.sh  # From the top: the first test in the list that may run now goes next.
done 3< configs/holiday_tests.txt
say "nothing to do now"
sleep "${IDLE_S:-600}"
exec bash scripts/holiday.sh
}
