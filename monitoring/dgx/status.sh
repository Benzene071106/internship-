#!/usr/bin/env bash
# What is going on on the DGX? Reads only: it starts, stops and changes nothing.
#   bash monitoring/dgx/status.sh
set -uo pipefail

section() { printf '\n== %s\n' "$1"; }

section "$(TZ=Asia/Kolkata date '+%a %d %b %H:%M IST')"
uptime
df -h "$HOME" | tail -1

section "GPU: used MiB, total MiB, busy %"
nvidia-smi -i 0 --query-gpu=memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits
used=$(nvidia-smi -i 0 --query-gpu=memory.used --format=csv,noheader,nounits)
if (( used <= 954 )); then echo "FREE"; elif (( used >= 14924 && used <= 15724 )); then echo "SHARED: the agreed 15,324 MiB of someone else (SHARED_BASELINE_MIB=15324)"; elif (( used <= 2048 )); then echo "only the scorecard and J6 would start"
else echo "BUSY: nothing of ours can start"; fi

section "Who holds the GPU: PID, MiB, owner, age, command"
nvidia-smi --query-compute-apps=pid,used_gpu_memory --format=csv,noheader,nounits | while IFS=', ' read -r pid mib; do
  printf '%s %s ' "$pid" "$mib"
  # A container hides the processes of other containers.
  ps -o user=,etime=,args= -p "$pid" 2>/dev/null | cut -c1-120 || true
  [[ -d /proc/$pid ]] || echo "(not visible from this container: ask the lab)"
done

section "J7"
tail -n 3 "$HOME/j7_shared.log" 2>/dev/null || echo "no J7 log"
pgrep -af 'queue_j7|start_j7_shared|queue_open_loop' || echo "no queue is waiting"

section "Sweeps: newest five"
# shellcheck disable=SC2012
for manifest in $(ls -t "$HOME"/sweeps/*/f1_grid_manifest.json 2>/dev/null | head -5); do
  python3 - "$manifest" <<'PY'
import collections, json, pathlib, sys
path = pathlib.Path(sys.argv[1])
data = json.loads(path.read_text())
states = collections.Counter(cell["status"] for cell in data["cells"].values())
print(path.parent.name, data["status"], dict(states), data.get("reason", ""))
PY
done

section "Our services: port, answers"
for port in 8000 8001 9090 9093 9100 9400 9410 8010; do
  printf '%s ' "$port"
  curl -s -o /dev/null -m 2 -w '%{http_code}\n' "http://127.0.0.1:$port/metrics" || true
done

section "Model weights on this host"
ls -d "$HOME"/hf/hub/models--* 2>/dev/null | sed 's|.*/models--||; s|--|/|' || true
