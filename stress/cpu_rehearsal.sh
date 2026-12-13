#!/usr/bin/env bash
# CPU-only rehearsal of the night queue: fake nvidia-smi and a fake `vllm serve`
# (real prefix cache keyed by cache_salt, vLLM-style /metrics and log lines).
# Catches integration bugs before a GPU slot. Proves nothing about real latency.
# Run it from a clean checkout of main (the queue preflight refuses anything else).
# crosscheck and openloop need vllm bench and a tokenizer, so they are skipped.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
venv=${REHEARSAL_VENV:-/tmp/rehearsal-venv}
out=${1:-/tmp/rehearsal-$(date +%Y%m%d-%H%M%S)}
if [[ ! -x $venv/bin/python ]]; then
  python3 -m venv --system-site-packages "$venv"
  "$venv/bin/pip" -q install -e "$here" aiohttp pyyaml prometheus_client nvidia-ml-py
  site=$("$venv/bin/python" -c 'import site; print(site.getsitepackages()[0])')
  mkdir -p "$site/vllm" && echo '__version__ = "0.11.1-fake"' > "$site/vllm/__init__.py"
fi
chmod +x "$here/stress/fakedgx/nvidia-smi" "$here/stress/fakedgx/vllm"
cd "$here"
PATH="$here/stress/fakedgx:$venv/bin:$PATH" DRY_RUN=1 \
  "$venv/bin/python" -m b200.night_queue --out "$out" \
  --jobs gateway-controls gateway controls-post repeats
sed -n '3,14p' "$out/STATUS.md"
