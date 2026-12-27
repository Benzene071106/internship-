#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

fail() { echo "$*" >&2; exit 1; }
selector=${CUDA_VISIBLE_DEVICES:-0}
[[ $selector =~ ^([0-9]+|GPU-[[:xdigit:]-]+)$ ]] || fail "Select a single GPU index or UUID in CUDA_VISIBLE_DEVICES"
[[ ${FORCE:-0} != 1 && ${FUNCTIONAL:-0} != 1 && ${DRY_RUN:-0} != 1 ]] ||
  fail "Use the measured B200 launcher settings"
model=Qwen/Qwen3-32B-FP8
floods=${FLOODS:-200 400}
[[ $floods =~ ^[1-9][0-9]{0,3}( [1-9][0-9]{0,3})*$ ]] || fail "FLOODS must be space-separated positive whole numbers"

command -v vllm >/dev/null ||
  fail "vllm is not on PATH; run: source ~/venvs/ops/bin/activate (or activate the venv that has vLLM), then retry"

mkdir -p "$HOME/sweeps"
out=$(mktemp -d "$HOME/sweeps/dgx-f3-coalitions-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
echo "Output: $out"

sample_gpu() {
  local i reading compact
  for i in 1 2 3; do
    if (( i > 1 )); then sleep 5; fi
    reading=$(timeout 5 nvidia-smi -i "$selector" --query-gpu=memory.used,utilization.gpu \
      --format=csv,noheader,nounits) || fail "GPU sample $i failed"
    compact=${reading//[[:space:]]/}
    [[ $reading != *$'\n'* && $compact =~ ^[0-9]+,([0-9]+)$ ]] ||
      fail "Invalid GPU sample $i"
    (( 10#${BASH_REMATCH[1]} <= 100 )) || fail "Invalid GPU utilization in sample $i"
    printf '%s\n' "$reading"
  done
}

sample_gpu > "$out/gpu-before.csv"
while IFS=, read -r memory utilization; do
  memory=${memory//[[:space:]]/}
  utilization=${utilization//[[:space:]]/}
  (( 10#$memory <= ${SHARED_BASELINE_MIB:-1648} + 400 && 10#$utilization < 30 )) ||
    fail "GPU preflight refused: $memory MiB, $utilization% utilization"
done < "$out/gpu-before.csv"

launcher_pid= watcher=
stop_server() {
  if [[ -n $watcher ]]; then kill "$watcher" 2>/dev/null || true; wait "$watcher" 2>/dev/null || true; watcher=; fi
  if [[ -n $launcher_pid ]]; then
    if [[ $(jobs -p) == "$launcher_pid" ]]; then
      kill -TERM "$launcher_pid" 2>/dev/null || true
    fi
    wait "$launcher_pid" 2>/dev/null || true
    launcher_pid=
  fi
}
trap stop_server EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

OUT="$out/server" MODEL="$model" QUEUE_SERVER_ONLY=1 bash b200/full_sweep.sh > "$out/launcher.log" 2>&1 &
launcher_pid=$!
ready="$out/server/queue-server.ready"
deadline=$((SECONDS + 1350))
until [[ -s $ready ]]; do
  kill -0 "$launcher_pid" 2>/dev/null || fail "vLLM launcher exited; see $out/launcher.log"
  (( SECONDS < deadline )) || fail "vLLM readiness timed out; see $out/launcher.log"
  sleep 2
done
mapfile -t server < "$ready"
upstream=${server[0]}
[[ $upstream == "http://127.0.0.1:${PORT:-8000}" ]] || fail "Unexpected vLLM URL in $ready"

status=0
if [[ ${CASES:-0} == 1 ]]; then  # J6: known-answer cases for F3 v4
  [[ ${server[2]} =~ ^[0-9]+$ ]] || fail "No vLLM PID in $ready"
  # Our container does not see other people's processes, but their memory counts.
  memory() { nvidia-smi -i "$selector" --query-gpu=memory.used --format=csv,noheader,nounits; }
  memory > "$out/gpu-memory.txt"
  while sleep "${SAMPLE_S:-5}"; do memory; done >> "$out/gpu-memory.txt" &
  watcher=$!
  python3 scripts/f3_cases.py run --upstream "$upstream" --model "$model" --pid "${server[2]}" \
    --out "$out/coalitions" > "$out/coalitions.log" 2>&1 || status=1
else
python3 scripts/f3_coalitions.py --upstream "$upstream" --model "$model" --floods $floods --repeats 3 \
  --max-tokens 128 --prompt-words 256 --out "$out/coalitions" > "$out/coalitions.log" 2>&1 || status=1
fi

stop_server
sample_gpu > "$out/gpu-after.csv"
if [[ ${CASES:-0} == 1 ]]; then
  cat "$out/gpu-before.csv" "$out/gpu-after.csv" | cut -d, -f1 > "$out/gpu-memory-idle.txt"
  python3 scripts/gpu_alone.py --server "$out/gpu-memory.txt" && python3 scripts/gpu_alone.py --memory "$out/gpu-memory-idle.txt" ||
    { echo "INVALID: someone else may have used the GPU, see $out/gpu-memory*.txt" >&2; status=1; }
fi
python3 - "$out" "$model" "$status" "$floods" <<'PY'
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

out = Path(sys.argv[1])
before = (out / "gpu-before.csv").read_text(encoding="utf-8").splitlines()
after = (out / "gpu-after.csv").read_text(encoding="utf-8").splitlines()
shared = any(int(line.split(",")[1]) > 10 for line in before + after)
manifest = {
    "label": "B200 (DGX) shared-GPU" if shared else "B200 (DGX)",
    "model": sys.argv[2],
    "status": "completed" if sys.argv[3] == "0" else "failed",
    "floods": [int(f) for f in sys.argv[4].split()],
    "commit": subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(),
    "gpu_columns": ["memory_used_mib", "utilization_percent"],
    "gpu_before_raw": before,
    "gpu_after_raw": after,
}
(out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
archive = out.with_name(out.name + ".zip")
with ZipFile(archive, "x", compression=ZIP_DEFLATED) as zipped:
    for path in sorted(out.rglob("*")):
        if path.is_file():
            zipped.write(path, Path(out.name) / path.relative_to(out))
print(f"Archive: {archive}")
PY

exit "$status"
