#!/usr/bin/env bash
# Pack what exists only on the DGX, to take it home. It reads our own results, deletes nothing and uses no GPU.
#   bash scripts/export_results.sh            # into ~/export; run it again later and it packs only runs that are new or have changed
# results-<time>.tar.gz   finished runs in ~/sweeps, and the score files and logs in ~
# sealed-<time>.tar.gz    the ten J8 cells that nobody has opened, and the J8 server logs. Do not open it (docs/evidence/open_loop_prereg.md).
# Runs that changed in the last 20 minutes are left for the next time. Files with a key in them stop the export.
set -euo pipefail

cd "$HOME"
out=$HOME/export now=$(date +%m%d-%H%M%S)
mkdir -p "$out"
work=$(mktemp -d "$out/.work.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
touch "$out/packed.txt"

shopt -s nullglob
for run in sweeps/*/ sweeps/*.zip; do
  run=${run%/}
  # A paused test goes on later, so a run counts as packed only while its files stay as they were.
  state="$run $(find "$run" -type f -printf '%P %s %T@\n' | sort | sha256sum | cut -c1-16)"
  if grep -qxF "$state" "$out/packed.txt"; then continue; fi
  # What scripts/score_finished.sh writes is complete as soon as it is there.
  if [[ $run != sweeps/cells-* && -n $(find "$run" -type f -mmin "-${FRESH_MIN:-20}" ! -name 'score*.json' ! -name verdict.json -print -quit) ]]; then echo "left for later, still changing: $run"; continue; fi
  echo "$run" >> "$work/runs"; echo "$state" >> "$work/states"
done
touch "$work/runs" "$work/states"
# Prometheus' own database and our copy of its programs say nothing that is not in the other files.
while read -r run; do find "$run" -type f ! -path '*/prometheus/*' ! -name '*.safetensors'; done < "$work/runs" > "$work/all"
find . -maxdepth 1 -type f \( -name '*.json' -o -name '*.log' -o -name '*.md' \) ! -name '.*' -printf '%P\n' >> "$work/all"
sealed='^sweeps/[^/]*j8-[^/]*/(cells/(p1024_o256|p512_o128)-|server/)|^sweeps/(scored-)?cells-j8[^/]*/cells/(p1024_o256|p512_o128)-'
grep -E "$sealed" "$work/all" | sort > "$work/sealed" || true
grep -Ev "$sealed" "$work/all" | sort > "$work/open" || true

# Sealed files are searched too, but only their names are ever printed.
keys='-----BEGIN [A-Z ]*PRIVATE KEY|gh[pousr]_[A-Za-z0-9]{30}|github_pat_[A-Za-z0-9_]{30}|hf_[A-Za-z0-9]{30}|sk-[A-Za-z0-9_-]{30}|Bearer [A-Za-z0-9._~+/-]{20}'
if tr '\n' '\0' < "$work/all" | xargs -0 -r grep -lIE -e "$keys" > "$work/keys"; then :; fi
if [[ -s $work/keys ]]; then echo "STOP, these files seem to hold a key:"; cat "$work/keys"; exit 1; fi

for part in open sealed; do
  [[ -s $work/$part ]] || { echo "$part: nothing new"; continue; }
  file=results-$now.tar.gz
  [[ $part == open ]] || file=sealed-$now.tar.gz
  tr '\n' '\0' < "$work/$part" | nice tar --null -T - -czf "$out/$file"
  tar -tzf "$out/$file" | wc -l | xargs echo "$file files:"
done
cat "$work/states" >> "$out/packed.txt"
cd "$out" && sha256sum ./*.tar.gz > SHA256SUMS && du -h ./*.tar.gz && cat SHA256SUMS
