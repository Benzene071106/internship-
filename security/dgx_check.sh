#!/usr/bin/env bash
# Supply chain checks that only the DGX can answer. Uses no GPU, but reads about 100 GB from disk, so it first waits
# until none of our queued GPU tests is left. Takes about 15 minutes after that. Changes nothing outside --out and stops nothing.
#   source ~/venvs/ops/bin/activate
#   nohup setsid bash security/dgx_check.sh ~/security-check > ~/security-check.log 2>&1 < /dev/null &
set -uo pipefail
export PIP_USER=0  # The DGX shell sets it to yes, and pip then refuses to install into a new environment.
out=${1:?usage: dgx_check.sh OUTPUT_FOLDER}
cd "$(dirname "$0")/.." || exit 1
mkdir "$out" && out=$(cd "$out" && pwd) || exit 1
ours='scripts/(after_j9|j9_after_fill|fill_cells)\.sh|security_last\.sh|stress\.(security|scorecard)_gpu|b200[./]f1_clean_sweep'
while pgrep -f "$ours" > /dev/null; do sleep "${WAIT_S:-60}"; done
failed=0
check() {  # name, command...: one line here, the whole output in the folder.
  local name=$1; shift
  if nice -n 19 "$@" > "$out/$name.txt" 2>&1; then echo "PASS $name"; else echo "FAIL $name: $(tail -1 "$out/$name.txt")"; failed=1; fi
}
echo "$(date '+%F %T') starting at commit $(git rev-parse --short HEAD), python $(command -v python3)"

# 1. Known vulnerabilities in the environment that really runs, vLLM included. pip-audit gets an environment of its own.
site=$(python3 -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
python3 -m pip list --format freeze > "$out/installed.txt" 2> /dev/null
check audit-tool bash -c 'python3 -m venv "$1/audit" && "$1/audit/bin/python" -m pip install -q pyyaml pip-audit==2.10.1' _ "$out"
check installed-packages "$out/audit/bin/python" security/pip_audit_gate.py --path "$site" --skip-editable
check checks-can-fail "$out/audit/bin/python" security/drill.py packages

# 2. The hash-locked packages install on this machine, and every module of ours imports with them.
check locked-install bash -c 'python3 -m venv "$1/locked" && "$1/locked/bin/python" -m pip install -q --require-hashes --only-binary :all: -r requirements-ops.lock' _ "$out"
check locked-imports "$out/locked/bin/python" scripts/check_imports.py

# 3. The model files are the ones Hugging Face publishes for that commit.
models=0
for snapshot in "${HF_HOME:-$HOME/hf}"/hub/models--*/snapshots/*/; do
  [[ -d $snapshot ]] || continue
  name=$(basename "$(dirname "$(dirname "$snapshot")")") commit=$(basename "$snapshot")
  name=model-${name#models--}-${commit:0:7}
  check "$name" python3 security/verify_model.py "${snapshot%/}" --hub --record "$out/$name.json"
  models=$((models + 1))
done
(( models )) || { echo "FAIL models: none found"; failed=1; }

rm -rf "$out/audit" "$out/locked"
(( failed )) && echo "RESULT: FAIL" || echo "RESULT: PASS"
echo "$(date '+%F %T') done"
exit "$failed"
