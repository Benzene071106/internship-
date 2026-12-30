#!/usr/bin/env bash
# Repeats what failed on 25 December only because the college had no internet. scripts/holiday.sh starts it.
#   bash scripts/after_outage.sh security --out DIR   # 17 checks of the Gateway on vLLM, about 25 minutes, before 16:00 IST
#   bash scripts/after_outage.sh packages --out DIR   # the installed Python packages; no GPU, needs the internet
#   bash scripts/after_outage.sh models --out DIR     # the model files; no GPU, reads about 100 GB, so it goes last
# DIR/result.json is written when the check came to its end, whatever its verdict is.
set -uo pipefail

part=${1:?security, packages or models} out=
shift
while (( $# )); do case $1 in --out) out=$(realpath -m "$2"); shift 2 ;; --resume) shift ;; *) echo "unknown: $1"; exit 2 ;; esac; done
cd "$(dirname "$0")/.." && mkdir -p "${out:?--out needs a folder}" || exit 2
run=$out/functional-$part-$(date +%m%d-%H%M%S)
case $part in
  security)
    python3 "$HOME/sec2/run.py" --out "$run"  # The same check as stress.security_gpu, with PyJWT from a folder of its own.
    [[ -s $run/security.json ]] && cp "$run/security.json" "$out/result.json" ;;
  packages | models)
    if [[ $part == packages ]]; then export HF_HOME=/nonexistent; fi  # Then it finds no model and says so; that line is expected.
    bash security/dgx_check.sh "$run" | tee "$run.log"
    if grep -rqsE 'name resolution|No matching distribution|Could not resolve|Connection refused' "$run" "$run.log"; then echo "no internet, this says nothing"; exit 1; fi
    grep -q '^RESULT:' "$run.log" || exit 1
    python3 -I -c 'import json, sys; print(json.dumps({"lines": sys.stdin.read().splitlines()}))' < "$run.log" > "$out/result.json" ;;
  *) echo "unknown: $part"; exit 2 ;;
esac
