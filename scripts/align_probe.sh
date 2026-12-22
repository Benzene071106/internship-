#!/usr/bin/env bash
# Run the alignment probe once on an idle GPU 0, after J7 is COMPLETE. About 5 minutes, mostly the start of vLLM.
#   bash scripts/align_probe.sh
# It refuses while J7 is unfinished, while a queue or sweep of ours is alive, or while anyone uses the GPU. It forces nothing.
set -euo pipefail

cd "$(dirname "$0")/.."
fail() { echo "STOP: $*" >&2; exit 1; }

grep -qs '"status": "COMPLETE"' "$HOME"/sweeps/j7-*/f1_grid_manifest.json || fail "J7 is not COMPLETE; it goes first"
if pgrep -af 'queue_j7|queue_open_loop|b200[./]f1_clean_sweep|stress.scorecard_gpu'; then fail "the job above is waiting for the GPU or using it"; fi
command -v vllm >/dev/null || fail "vllm is not on PATH; run: source ~/venvs/ops/bin/activate"
[[ -z $(git status --porcelain) ]] || fail "the clone is not clean"
idle() {
  local used busy
  for _ in 1 2 3; do
    IFS=, read -r used busy < <(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits) || return 1
    (( used <= 954 && busy < 5 )) || return 1
    sleep "${SAMPLE_S:-5}"
  done
}
idle || fail "the GPU is in use: $(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader)"

out=$HOME/sweeps/align-$(git rev-parse --short=7 HEAD)
mkdir -p "$HOME/sweeps"
mkdir "$out" || fail "$out already exists; the probe is scored once"
launcher=
stop_server() { [[ -z $launcher ]] || { kill -TERM "$launcher" 2>/dev/null || true; wait "$launcher" 2>/dev/null || true; launcher=; }; }
trap stop_server EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

CUDA_VISIBLE_DEVICES=0 OUT="$out/server" MODEL=Qwen/Qwen3-32B-FP8 QUEUE_SERVER_ONLY=1 bash b200/full_sweep.sh > "$out/launcher.log" 2>&1 &
launcher=$!
deadline=$((SECONDS + 1350))
until [[ -s $out/server/queue-server.ready ]]; do
  kill -0 "$launcher" 2>/dev/null || fail "vLLM did not start; see $out/launcher.log"
  (( SECONDS < deadline )) || fail "vLLM took too long; see $out/launcher.log"
  sleep 2
done
read -r base < "$out/server/queue-server.ready"
nvidia-smi -i 0 --query-compute-apps=pid,used_memory --format=csv > "$out/gpu-apps-before.csv"
python3 scripts/align_probe.py --base "$base" --out "$out"
nvidia-smi -i 0 --query-compute-apps=pid,used_memory --format=csv > "$out/gpu-apps-after.csv"
stop_server
cmp -s <(cut -d, -f1 "$out/gpu-apps-before.csv") <(cut -d, -f1 "$out/gpu-apps-after.csv") ||
  fail "another process came or went on the GPU: the run is INVALID"
echo "Result: $out/align_probe.json"
