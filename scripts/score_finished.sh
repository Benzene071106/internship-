#!/usr/bin/env bash
# Score every finished test, once each, and show the verdicts. Uses no GPU and touches no run.
#   bash scripts/score_finished.sh 2>&1 | tee -a ~/score_finished.log       # call it again later for the tests that end later
# A score file that exists is never written again, whatever it says. A scorer that refuses, or stops with an error, leaves no
# file, so its test stays open. Do not change a scorer because of its verdict.
set -uo pipefail

cd "$(dirname "$0")/.."
sweeps=$HOME/sweeps
exec 9> "$HOME/.score_finished.lock"
flock -n 9 || { echo "STOP: scoring runs already"; exit 1; }
echo "$(date '+%F %T') scoring with $(git rev-parse --short=7 HEAD)"

once() {  # once FILE COMMAND...: the command writes FILE
  local file=$1; shift
  if [[ -e $file ]]; then echo "scored before: $file"; return; fi
  echo "== $*"
  "$@" || true  # 1 is also the exit code of a FAIL.
  [[ -s $file ]] || echo "NOT SCORED, see above: $file"
}
save() { local file=$1; shift; "$@" > "$file.part" && mv "$file.part" "$file"; }  # For scorers that only print.

for job in j9 j10 j11 j12; do  # Cell by cell: docs/evidence/cell_rule_amendment.md
  mapfile -t runs < <(grep -ls kv_cache_tokens "$sweeps"/{,fill-}"$job"-*/f1_grid_manifest.json)  # Others ended before their first cell.
  (( ${#runs[@]} )) || { echo "$job: not run yet"; continue; }
  cells=$sweeps/cells-$job
  [[ -d $cells ]] || python3 -m b200.clean_cells --out "$cells" "${runs[@]%/*}" || { echo "$job: not complete yet"; continue; }
  case $job in
    j9) once ~/f2_new_shapes_score.json python3 scripts/f2_rate_score.py "$cells" --json-out ~/f2_new_shapes_score.json ;;
    j10) once ~/f2_light_score.json python3 scripts/f2_light_score.py "$cells" --json-out ~/f2_light_score.json; continue ;;
    j11) once ~/j11_f2_score.json python3 scripts/j11_f2_score.py "$cells" --json-out ~/j11_f2_score.json
         once ~/f2_v5_j11_score.json python3 scripts/f2_v5_score.py J "$cells" --json-out ~/f2_v5_j11_score.json ;;
    j12) once ~/f2_v5_j12_score.json python3 scripts/f2_v5_score.py K "$cells" --json-out ~/f2_v5_j12_score.json; continue ;;
  esac
  once ~/"f1_${job}_score.json" python3 scripts/f1_new_shapes_score.py "$cells" --json-out ~/"f1_${job}_score.json"
done

j6=
for folder in "$sweeps"/dgx-f3-coalitions-*/; do
  if [[ -s $folder/coalitions/f3_cases.jsonl ]] && grep -qs '"status": "completed"' "$folder/manifest.json"; then j6=$folder/coalitions/f3_cases.jsonl; break; fi
done
if [[ -n $j6 ]]; then  # F3 first: the plan for several teams at once is scored only after it.
  once ~/f3_v4_verdict.json python3 scripts/f3_cases.py score "$j6" --json-out ~/f3_v4_verdict.json
  once ~/f3_shared_j6.json save ~/f3_shared_j6.json python3 scripts/f3_shared_cases.py score "$j6"
  once ~/f4_v4_j6.json save ~/f4_v4_j6.json python3 -m forecast.burst j6 "$j6"
  once ~/policy_mix_j6.json python3 scripts/policy_mix_check.py score j6 "$j6" --f3-verdict ~/f3_v4_verdict.json --json-out ~/policy_mix_j6.json
else echo "j6: no completed run yet"; fi

j3=
for folder in "$sweeps"/j3-*/; do
  if grep -qs '"status": "COMPLETE"' "$folder/f1_grid_manifest.json" && python3 scripts/gpu_alone.py "$folder"; then j3=$folder; break; fi
done
if [[ -n $j3 ]]; then once ~/f4_j3_score.json python3 -m forecast.j3 score "$j3" --json-out ~/f4_j3_score.json
else echo "j3: no valid run yet"; fi

measured() { [[ -s $sweeps/holiday-$1/result.json ]] || { echo "$1: not run yet"; return 1; }; }
out=$sweeps/holiday-f3-second-b
if measured f3-second-b; then
  once "$out/verdict.json" python3 scripts/f3_second.py --score "$out"
  once "$out/policy_mix.json" python3 scripts/policy_mix_check.py score f3-second "$out/trials.jsonl" --f3-verdict "$out/verdict.json" --json-out "$out/policy_mix.json"
fi
out=$sweeps/holiday-f4-trouble
if measured f4-trouble; then once "$out/score.json" save "$out/score.json" python3 -m forecast.trouble --score "$out"; fi
out=$sweeps/holiday-f4-late-probe-b
if measured f4-late-probe-b; then once "$out/score.json" save "$out/score.json" python3 -m scripts.late_probe --score "$out"; fi
for name in fair-queue limits; do
  out=$sweeps/holiday-$name
  if measured "$name"; then once "$out/policy_check.json" python3 scripts/policy_limits_check.py score "$name" "$out"; fi
done
out=$sweeps/holiday-worst-case
if measured worst-case; then
  once "$out/score.json" python3 -m stress.worst_case --score "$out"
  run=$out/$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["folder"])' "$out/result.json")
  once "$out/score_f4.json" save "$out/score_f4.json" python3 -m forecast.worst_case "$run"
  once "$out/shadow.json" python3 scripts/shadow_worst_case.py --score "$out"
fi

echo; echo "All verdicts, also of the tests that score themselves:"
python3 -I - "$HOME" <<'PY'
import json
from pathlib import Path
import sys

home = Path(sys.argv[1])
files = [f for p in ("f[1-4]_*.json", "policy_mix_j6.json", "j11_*.json", "sweeps/align-*/align_probe.json", "sweeps/prefix-*/result.json", "sweeps/model-*/result.json",
                     "sweeps/scorecard-gpu-*/gpu.json", "sweeps/holiday-*/*.json", "sweeps/holiday-worst-case/run-*/attack/result.json")
         for f in sorted(home.glob(p))]
for file in files:
    found = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(found, dict):
        continue
    shown = {k: v for k, v in found.items() if isinstance(v, str) and k in ("verdict", "band", "simulator", "status")}
    if shown:
        print(f"  {file.relative_to(home)}: " + ", ".join(f"{k} {v}" for k, v in shown.items()))
PY
