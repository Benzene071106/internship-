#!/usr/bin/env bash
# Run after Stage 0. Each arm uses the normal sweep preflight and its own OUT.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
root=${DIAG_OUT_ROOT:-$HOME/sweeps/diagnostics}
mkdir -p "$root"
out=$(mktemp -d "$root/dip_$(date +%Y%m%d-%H%M%S)_XXXXXX")
echo "Diagnosis results: $out"

# Match the Stage 0 server settings. Only B overrides the token budget.
export MODEL=Qwen/Qwen3-32B-FP8 MAX_SEQS=512 MAX_LEN=4096 GPU_UTIL=0.85
export VLLM_ATTENTION_BACKEND=FLASH_ATTN VLLM_USE_FLASHINFER_SAMPLER=0
export SHAPES=256:64 LEVELS=128,256,320,384,448 DURATION=180 WARMUP=30 FORCE=0 STREAM_REQUESTS=1

echo "Run A: vLLM default token budget"
OUT="$out/A" MAX_BATCHED_TOKENS= bash "$HERE/full_sweep.sh"
echo "Run B: --max-num-batched-tokens 8192"
OUT="$out/B" MAX_BATCHED_TOKENS=8192 bash "$HERE/full_sweep.sh"
echo "Compare $out/{A,B}/{points_p256_o64.csv,requests_p256_o64.csv,vllm_*.log}"
