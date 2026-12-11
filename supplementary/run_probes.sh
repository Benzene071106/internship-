set -Eeuo pipefail
r=$1
source "$HOME/venvs/ops/bin/activate"
unset FORCE OPS_API_KEY VLLM_API_KEY
export PYTHONDONTWRITEBYTECODE=1
exec >> "$r/run-order.log" 2>&1
date -u
while tmux list-panes -t prep:stage1-supp-probe >/dev/null 2>&1; do sleep 5; done
if test -s "$r/contention.csv"; then echo 'Contention probe recorded'; else echo 'Contention probe did not produce a summary'; fi
curl -fsS -m 3 http://127.0.0.1:18000/health >/dev/null
printf 'Starting c=1, at most 2 requests per second, 1000 retained pairs plus 50 discarded pairs per order\n'
rc=0
python -B -m supplementary.gateway_probe live --out "$r/live" > "$r/live.log" 2>&1 || rc=$?
printf 'Live probe exit %s\n' "$rc"
printf 'Starting CPU-only fixed SSE test, exactly 5000 requests\n'
python -B -m supplementary.gateway_probe stub --out "$r/cpu" > "$r/cpu.log" 2>&1
date -u
printf 'CPU-only fixed SSE test finished\n'
exit "$rc"
