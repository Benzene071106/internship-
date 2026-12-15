# F2 advisory preflight

From the source checkout:

```bash
python -m twinloop preflight --change change.json --mechanism reviewed-serving.json --audit audit.sqlite
```

The change JSON contains `shape` (prompt and maximum output tokens), `concurrency`, the configured SLO `group`, and the observed `serving` configuration. The mechanism JSON holds the reviewed configuration separately. The CLI prints a verdict and its reason, and records the inputs, outputs, model-lock SHA-256, and provenance in the existing append-only SQLite audit store.

The locked chunk-log-queue recipe and its inner-validation upper residual bound supply client TTFT. The existing per-shape F1 throughput curve fits the same screened cohort and is labelled separately in every verdict. The locked TTFT recipe does not predict throughput itself. Model fitting uses the historical commit pinned by the lock and excludes the two historical suspect rows. No holdout or live GPU call is involved. The reviewed lock and model modules arrive with PR #8; their absence gives UNKNOWN. A preflight can only PASS with a PASS validation gate, a measured shape and supported concurrency, finite predictions, and a TTFT upper bound that satisfies the SLO. The KV wall remains RISKY. A failed gate or configuration mismatch blocks the change. The recalibration rule and existing validation thresholds are untouched.

## Gate on proposed changes in CI

Serving changes are proposed as JSON files in [`changes/`](../changes/README.md).
The `f2-change-gate` CI job runs `python scripts/f2_gate.py`, which evaluates
every file against `configs/serving_b200.json` and fails the pull request on
**RISKY** or **BLOCK**. **UNKNOWN** passes with a warning while the F1 gate is
CANDIDATE; `--strict` makes it fail. Each verdict is written to the job summary
and to the audit store. The predictions are model estimates from the historical
B200 sweep, not measurements.
