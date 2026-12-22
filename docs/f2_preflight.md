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

## Validity domain: concurrency above KV capacity

The response-curve estimate is trusted only where concurrency is at or below the KV capacity of the shape. Above it, the pre-flight returns RISKY and does not use the point estimate (`twinloop/f2_preflight.py`: `c_over_kv > 1` gives "proposed concurrency exceeds the KV capacity"). The reason is measured: on the KV-capped T4 sweep the leave-one-shape-out median TTFT p95 error was 97.85% (FAIL), against 7.60% on the unsaturated T4 sweep. At the 3 s SLO the RISKY rule still caught 11 of 11 breaches on that sweep, with 3 false alarms and 2 correct clears. [KV-capped evidence](evidence/t4_kvpressure/README.md) · [T4 breach backtest](evidence/t4_backtest.md) · [Roadmap for hardware coverage](roadmap_hardening.md)

## F2 v4: judged with the engine simulator (candidate)

```bash
python scripts/f2_gate.py --rule v4 changes/my-change.json
```

The rule above knows four shapes and answers UNKNOWN for the rest. v4 simulates the server for any prompt of 256 to 2048 tokens and output of 64 to 640, up to about twice the KV capacity, and checks both targets in `configs/slos.yaml`, TTFT and inter-token latency. It adds one answer: **BORDERLINE**, too close to call, measure first. Give the load as `concurrency` or, for real users who arrive at random, as `rate_per_s` ([plan for its test](evidence/f2_rate_prereg.md)). BORDERLINE fails the gate. RISKY and BORDERLINE come with the highest load it found safe.

v4 is off by default and has not been tested on the GPU. Until `status` in `configs/f2_v4.json` is PASS, a change that looks safe gets UNKNOWN. If the simulator's constants change, v4 refuses to answer until it is calibrated again. At light load, where the 3 s and 5 s targets are decided, its margins are still so wide that most answers are BORDERLINE; [tier H](evidence/f2_light_prereg.md) is the test that would fix that. [Plan, old-data results and limits](evidence/f2_v4_prereg.md)
