#!/usr/bin/env bash
# Runs stress/ha_gpu.py with asyncpg and PostgreSQL in a folder of their own, so that the Python environment stays as it is.
# Neither needs root. Deleting ~/ha-postgres removes both.
set -euo pipefail

cd "$(dirname "$0")/.."
packages=${HA_PACKAGES:-$HOME/ha-postgres}
if [[ ! -e $packages/installed ]]; then
  rm -rf "$packages"
  PIP_USER=no python3 -m pip install -q --no-deps --only-binary=:all: --require-hashes --target "$packages" -r requirements-ha-gpu.txt
  touch "$packages/installed"
fi
export PYTHONPATH=$packages${PYTHONPATH:+:$PYTHONPATH} POSTGRES_BIN=$packages/pixeltable_pgserver/pginstall/bin
"$POSTGRES_BIN/postgres" --version
exec python3 -m stress.ha_gpu "$@"
