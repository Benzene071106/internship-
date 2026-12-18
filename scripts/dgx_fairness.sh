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
floods=${FLOODS:-100 150}
[[ $floods =~ ^[1-9][0-9]{0,3}( [1-9][0-9]{0,3})*$ ]] || fail "FLOODS must be space-separated positive whole numbers"
distinct=${DISTINCT_PROMPTS:-0}
[[ $distinct == 0 || $distinct == 1 ]] || fail "DISTINCT_PROMPTS must be 0 or 1"
retry=${CSE_RETRY:-0}
[[ $retry == 0 || $retry == 1 ]] || fail "CSE_RETRY must be 0 or 1"
extra=()
(( distinct )) && extra=(--distinct-prompts)
(( retry )) && extra+=(--cse-retry)

command -v vllm >/dev/null ||
  fail "vllm is not on PATH; run: source ~/venvs/ops/bin/activate (or activate the venv that has vLLM), then retry"

mkdir -p "$HOME/sweeps"
out=$(mktemp -d "$HOME/sweeps/dgx-fairness-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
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
  (( 10#$memory <= 2048 && 10#$utilization < 30 )) ||
    fail "GPU preflight refused: $memory MiB, $utilization% utilization"
done < "$out/gpu-before.csv"

launcher_pid=
stop_server() {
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
read -r upstream < "$ready"
[[ $upstream == "http://127.0.0.1:${PORT:-8000}" ]] || fail "Unexpected vLLM URL in $ready"

status=0
for flood in $floods; do
  python3 scripts/fairness.py --upstream "$upstream" --model "$model" --flood "$flood" \
    --prompt-words 256 --max-tokens 128 ${extra[@]+"${extra[@]}"} --label "B200 (DGX)" --out "$out/flood$flood" || status=1
done

stop_server
sample_gpu > "$out/gpu-after.csv"
python3 - "$out" "$model" "$status" "$floods" "$distinct" "$retry" <<'PY'
import json
from pathlib import Path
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
    "distinct_prompts": sys.argv[5] == "1",
    "cse_retry": sys.argv[6] == "1",
    "prompt_words": 256,
    "max_tokens": 128,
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
