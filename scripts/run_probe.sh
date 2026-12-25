#!/usr/bin/env bash
# Run one GPU probe once, on an idle GPU 0. It refuses while a test that goes first is unfinished, while a queue or sweep of
# ours is alive, or while anyone uses the GPU. It forces nothing and stops only the vLLM that it started.
#   bash scripts/run_probe.sh align                  after J7, about 5 minutes
#   bash scripts/run_probe.sh prefix                 after J7, align and J8, about 65 minutes
#   MODEL=<name> bash scripts/run_probe.sh model     the same, about 80 minutes; needs the weights on this machine
set -euo pipefail

cd "$(dirname "$0")/.."
fail() { echo "STOP: $*" >&2; exit 1; }

probe=${1:-}
model=Qwen/Qwen3-32B-FP8
complete() { grep -qs '"status": "COMPLETE"' "$HOME"/sweeps/{,disturbed-}"$1"-*/f1_grid_manifest.json || fail "${1^^} is not COMPLETE; it goes first"; }
case $probe in
  align) script=align_probe.py; result=align_probe.json; seqs=512 ;;
  prefix) script=prefix_sweep.py; result=result.json; seqs=2048 ;;
  model) script=model_sweep.py; result=result.json; seqs=2048; model=${MODEL:-} ;;
  *) fail "say which probe: align, prefix or model" ;;
esac
complete j7
if [[ $probe != align ]]; then
  complete j8
  if ! compgen -G "$HOME/sweeps/align-*/align_probe.json" >/dev/null; then
    echo "the alignment probe goes first"
    env -u MODEL bash scripts/run_probe.sh align || echo "it has no result; going on without it"  # No later scorer reads it.
  fi
fi
if [[ $probe == model ]]; then
  [[ $model =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || fail "set MODEL to a Hugging Face name such as org/model"
  config=$(compgen -G "${HF_HOME:-$HOME/hf}/hub/models--${model/\//--}/snapshots/*/config.json" | head -1) ||
    fail "the weights of $model are not on this machine; this script does not download them"
  ! grep -q '"Qwen3ForCausalLM"' "$config" || fail "$model has the architecture that we already measured"
fi
if pgrep -af 'queue_j7|start_j7_shared|queue_open_loop|b200[./]f1_clean_sweep|stress.scorecard_gpu|dgx_f3_coalitions|forecast.j3'; then fail "the job above is waiting for the GPU or using it"; fi
command -v vllm >/dev/null || fail "vllm is not on PATH; run: source ~/venvs/ops/bin/activate"
ulimit -n 65536 2>/dev/null || ulimit -n "$(ulimit -Hn)"
[[ -z $(git status --porcelain) ]] || fail "the clone is not clean"
idle() {
  local used busy base=${SHARED_BASELINE_MIB:-0}  # docs/evidence/shared_gpu_amendment.md
  for _ in 1 2 3; do
    IFS=, read -r used busy < <(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits) || return 1
    (( busy < 5 && (base ? used >= base - 400 && used <= base + 400 : used <= 954) )) || return 1
    sleep "${SAMPLE_S:-5}"
  done
}
idle || fail "the GPU is in use: $(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader)"

! compgen -G "$HOME/sweeps/$probe-*/$result" || fail "this probe already has a result; it is scored once"
out=$HOME/sweeps/$probe-$(git rev-parse --short=7 HEAD)
mkdir -p "$HOME/sweeps"
mkdir "$out" || fail "$out is left from a stopped run; look at it, then move it away"
launcher= watcher=
stop_server() { [[ -z $launcher ]] || { kill -TERM "$launcher" 2>/dev/null || true; wait "$launcher" 2>/dev/null || true; launcher=; }; }
trap '[[ -z $watcher ]] || kill "$watcher" 2>/dev/null || true; stop_server' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

CUDA_VISIBLE_DEVICES=0 HF_HUB_OFFLINE=1 OUT="$out/server" MODEL=$model MAX_SEQS=$seqs QUEUE_SERVER_ONLY=1 \
  bash b200/full_sweep.sh > "$out/launcher.log" 2>&1 &
launcher=$!
deadline=$((SECONDS + 1350))
until [[ -s $out/server/queue-server.ready ]]; do
  kill -0 "$launcher" 2>/dev/null || fail "vLLM did not start; see $out/launcher.log"
  (( SECONDS < deadline )) || fail "vLLM took too long; see $out/launcher.log"
  sleep 2
done
mapfile -t server < "$out/server/queue-server.ready"  # URL, alias, PID, GPU index, GPU UUID, log, ...
nvidia-smi -i 0 --query-compute-apps=pid,used_memory --format=csv > "$out/gpu-apps-before.csv"
# Processes of other containers are not in that list, but their memory counts.
memory() { nvidia-smi -i 0 --query-gpu=memory.used --format=csv,noheader,nounits; }
memory > "$out/gpu-memory.txt"
while sleep "${SAMPLE_S:-5}"; do memory; done >> "$out/gpu-memory.txt" &
watcher=$!
python3 "scripts/$script" --base "${server[0]}" --model "$model" --vllm-log "${server[5]}" --out "$out"
nvidia-smi -i 0 --query-compute-apps=pid,used_memory --format=csv > "$out/gpu-apps-after.csv"
kill "$watcher"; watcher=
stop_server
alone() {  # The same processes, memory that stood still, and an empty GPU once our server is gone.
  cmp -s <(cut -d, -f1 "$out/gpu-apps-before.csv") <(cut -d, -f1 "$out/gpu-apps-after.csv") || return 1
  python3 scripts/gpu_alone.py --server "$out/gpu-memory.txt" || return 1
  local try
  for try in 1 2 3 4; do if idle; then return 0; fi; sleep "${SAMPLE_S:-5}"; done
  return 1
}
alone || {
  mv "$out/$result" "$out/invalid-$result"
  fail "another process may have used the GPU: the run is INVALID, and its result is now called invalid-$result; see gpu-*.csv and gpu-memory.txt"
}
echo "Result: $out/$result"
