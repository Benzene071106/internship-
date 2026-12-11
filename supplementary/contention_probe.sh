set -Eeuo pipefail
r=$1
source "$HOME/venvs/ops/bin/activate"
export PYTHONDONTWRITEBYTECODE=1
unset FORCE OPS_API_KEY VLLM_API_KEY
wrapper=$(tmux list-panes -t prep:vllm75 -F '#{pane_pid}')
pid=$(ps --no-headers --ppid "$wrapper" -o pid=,comm= | awk '$2=="vllm" {print $1}')
[[ $pid =~ ^[0-9]+$ ]]
worktree=$(readlink -f "/proc/$wrapper/cwd")
server_log="$HOME/runs/fit-vllm75-20261211.oZKVxa/vllm.log"
base=http://127.0.0.1:18000
curl -fsS -m 3 "$base/health" >/dev/null
{
    date -u
    printf 'Server checkout %s\n' "$worktree"
    git -C "$worktree" rev-parse HEAD
    printf 'Live process argv\n'; ps -p "$pid" -o args=
    printf 'Original launcher command\n'; grep -- 'vllm serve' "$(dirname "$server_log")/run.sh"
    printf 'This 0.75 profile differs from the approved 0.85 profile and is not comparable to the published sweep in KV-limited regions. Supplementary evidence only.\n'
    printf 'Visible logins\n'; who
    printf 'Visible GPU compute processes\n'; nvidia-smi --query-compute-apps=pid,process_name,used_gpu_memory --format=csv || true
    printf 'Visible current benchmark session names\n'; tmux list-panes -a -F '#{session_name}:#{window_name} #{pane_current_command}'
    for i in 1 2 3; do nvidia-smi --query-gpu=timestamp,memory.used,memory.free,utilization.gpu --format=csv; [[ $i == 3 ]] || sleep 5; done
} > "$r/context.txt"
printf 'contention estimate, shared GPU, gpu_util 0.75\n' > "$r/contention.log"
nvidia-smi --query-gpu=timestamp,memory.used,memory.free,utilization.gpu,power.draw --format=csv -l 5 > "$r/contention-gpu.csv" &
sampler=$!
trap 'kill "$sampler" 2>/dev/null || true; wait "$sampler" 2>/dev/null || true' EXIT
python -m b200.loadtest --base "$base" --model Qwen/Qwen3-32B-FP8 --levels 16,64 --prompt-len 256 --max-tokens 64 --duration 60 --warmup 20 --seed 7 --stream --vllm-pid "$pid" --vllm-log "$server_log" --out "$r/contention.csv" >> "$r/contention.log" 2>&1
