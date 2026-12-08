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
python3 "$root/b200/publish_results.py" "$1" || {
  echo "publish failed: publisher unavailable" >&2
}
