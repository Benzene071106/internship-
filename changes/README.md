# Proposed serving changes

Each JSON file here proposes a serving change: the request `shape`
`[prompt_tokens, max_output_tokens]`, the target `concurrency`, the SLO `group`
from `configs/slos.yaml`, and the `serving` configuration it will run on.

CI runs `python scripts/f2_gate.py` on every file in this folder. The gate
evaluates each change with the F2 preflight against `configs/serving_b200.json`
and the locked F1 model, and fails the pull request when a change is:

- **RISKY**: the upper TTFT p95 prediction exceeds the group SLO, or the
  concurrency exceeds the KV-cache capacity;
- **BLOCK**: the serving configuration differs from the reviewed one, or the F1
  validation gate is FAIL.

**UNKNOWN** (outside the measured training region, or F1 not yet approved on a
clean sweep) passes with a warning. Predictions are model estimates from the
historical B200 sweep, not measurements.

Add a change by opening a pull request with a new file here; the gate verdict
appears in the CI job summary.
