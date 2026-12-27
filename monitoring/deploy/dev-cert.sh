#!/usr/bin/env bash
# Local demo only. Never use a self-signed demo certificate in production.
set -euo pipefail
dir=${1:?Pass an existing private directory outside the repository}
umask 077
if [[ ! -d "$dir" || -e "$dir/dev.key" || -e "$dir/dev.crt" || -L "$dir/dev.key" || -L "$dir/dev.crt" ]]; then
  echo "Use an existing private directory with no dev.key or dev.crt" >&2
  exit 1
fi
openssl req -x509 -nodes -newkey rsa:2048 -days 7 \
  -subj /CN=localhost -addext subjectAltName=DNS:localhost \
  -keyout "$dir/dev.key" -out "$dir/dev.crt"
