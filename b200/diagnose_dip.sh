#!/usr/bin/env bash
# Run after Stage 0 in the ops venv. Pass Stage 0's effective token budget from its vLLM log.
# OUT must be a new directory. Each arm runs through full_sweep.sh and gets its own server.
set -euo pipefail

if [[ $# != 1 || ! $1 =~ ^[1-9][0-9]*$ ]]; then
  echo "Usage: bash b200/diagnose_dip.sh <stage0-max-num-batched-tokens>" >&2
  exit 1
fi
stage0_tokens=$1
if [[ $stage0_tokens == 8192 ]]; then
  echo "Stage 0 used 8192 tokens. Both arms will measure repeatability at the same budget." >&2
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
OUT=${OUT:-$HOME/sweeps/diagnose-dip-$(date +%Y%m%d-%H%M%S)-$$}
mkdir "$OUT" || { echo "Cannot reserve a new diagnosis directory at $OUT" >&2; exit 1; }
echo "Diagnosis output: $OUT"

export SHAPES=256:64 LEVELS=128,256,384 DURATION=180 RECORD_GPU_CLOCKS=1 FORCE=0
echo "Run A: Stage 0 token budget ($stage0_tokens)"
OUT="$OUT/A" MAX_BATCHED_TOKENS="$stage0_tokens" bash "$HERE/full_sweep.sh"
echo "Run B: 8192 batched tokens"
OUT="$OUT/B" MAX_BATCHED_TOKENS=8192 bash "$HERE/full_sweep.sh"
