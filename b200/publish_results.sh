#!/usr/bin/env bash
# Best-effort result publication using the machine's existing Git authentication.
set -u
if [[ $# != 1 ]]; then
  echo "publish failed: expected OUT_DIR" >&2
  exit 0
fi
root="$(cd "$(dirname "$0")/.." && pwd)" || { echo "publish failed: checkout unavailable" >&2; exit 0; }
if ! command -v python3 >/dev/null; then
  echo "publish failed: python3 unavailable" >&2
  exit 0
fi
out="$(cd "$1" && pwd)" || { echo "publish failed: output unavailable" >&2; exit 0; }
cd "$root" || { echo "publish failed: checkout unavailable" >&2; exit 0; }
python3 -m b200.publish_results "$out" || {
  echo "publish failed: publisher unavailable" >&2
}
