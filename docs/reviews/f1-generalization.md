# F1 exclusions and cross-shape candidate review

## Outcome

Review branch `codex/f1-generalization`, based on main `c08787e972af0b352ad946a7b4b2ff88fcf5f789`. The fixed 30% median APE gate remains unchanged. **Overall FAIL**: throughput improves, but TTFT does not meet the gate and the short/short throughput fold also fails. This is a development comparison on a previously inspected historical shared-GPU sweep, not independent validation or new hardware evidence.

Harshit explicitly requested collaboration with B and production-fitter edits on 9 December 2026. B was notified on PR #5: https://github.com/Benzene071106/internship-/pull/5#issuecomment-7548106331 . No reply or approval from B is implied. Nothing is merged to main. No DGX commands, held-out traffic, or changes under b200/, gateway/, bench/ or configs/slos.yaml.

## Production changes

- `twin/f1_curves.py`: exclude 2048:64 at concurrency 256 and 384 from fitting and scoring, even if `valid=True`. Explicit invalid rows and held-out-tagged rows are also refused. Shape names provide a fallback if token columns are absent. Per-shape fits expose excluded counts/reasons. Raw input is not mutated. These two levels remain excluded until a reviewed clean-repeat replacement explicitly changes the policy; simply labeling a fresh CSV valid does not lift the exclusion.
- `fit_response_rows` fits nonnegative service demand `c*o/throughput = a*p + b*o + d*c*p + e*c*o`. Existing NumPy/SciPy dependencies are used; no dependency additions. Fitting minimizes relative service-demand residuals. Cross-shape TTFT uses log-linear coefficients on `[1, log(c), log(p), log(o), log1p(c/KV_capacity)]`. Prediction consumes workload inputs and configured capacity, not target outcomes or GPU telemetry.
- Every LOSO fold fits only the other three shapes. Cross-shape model training/scoring is pre-KV; beyond-KV rows are separately identified and predictions return unknown there. Existing per-shape post-KV descriptive curves remain available, with suspect points excluded. Insufficient feature rank returns unknown instead of a falsely successful fit.
- Production `evaluate_shapes` uses the cross-shape model and includes eligible/scored coverage and per-metric 30% statuses. The offline diagnostic reports overall and per-fold coverage, errors, exclusions, and nonphysical/missing predictions.

## Offline LOSO results

Source results commit: `13158109e3cef666a2817c5668676605a99ae36c`, `results/sweep/points_*.csv`. 25 eligible steady-state rows after the same screening in both methods. Percentages below are median absolute percentage errors; targets are server output throughput and client TTFT p95. The legacy comparator is the original mean of other shapes' curves, not an in-sample fit.

| Excluded shape | Rows | Legacy throughput | Candidate throughput | Legacy TTFT | Candidate TTFT |
|---|---:|---:|---:|---:|---:|
| 256:64 | 8 | 57.484% | 47.625% FAIL | 189.050% | 27.253% PASS |
| 256:512 | 8 | 65.752% | 21.087% PASS | 88.930% | 43.499% FAIL |
| 2048:64 | 5 | 376.797% | 13.994% PASS | 36.039% | 41.558% FAIL |
| 2048:512 | 4 | 42.740% | 17.723% PASS | 26.409% | 74.967% FAIL |
| Pooled | 25 | 65.283% | 19.368% PASS | 43.575% | 43.163% FAIL |

Exact metrics, MAE, source, training shapes, and exclusions: [results JSON](f1-generalization-results.json).

```bash
python -m eval.f1_sweep_gate --model legacy
python -m eval.f1_sweep_gate --model candidate
```

Both commands exit 1 because the aggregate gate fails. No points were removed because of their prediction error. All four folds remain in the report, including the TTFT regressions. This is not a claim of generalization solved.

### Exploratory attempts disclosed

A log-linear throughput/TTFT model on the same input features was tried first: pooled throughput 51.220%, TTFT 43.163%. The nonnegative service model improved throughput to 19.368%. Applying that same service basis directly to TTFT gave 45.654%, so the log-linear TTFT candidate was retained. The sweep informed model choice, so these are development LOSO results; clean new repeats and an independently specified validation must confirm any improvement. No hyperparameter search or tolerance relaxation was used.

## Tests and dependencies

Only existing NumPy and SciPy are used. Synthetic fixtures test exclusions through both production APIs, invalid/held-out-tag filtering, no mutation or target-outcome leakage, distinct beyond-KV handling, insufficient coverage, input validation, and exact recovery of a known cross-shape service law. The synthetic recovery pass is a software test, not a real-data benchmark.

The branch carries the earlier alert-test fix and regenerated C60 sample because current main otherwise fails three tests after B changed from two to four SLO groups. Those prerequisite changes preserve config thresholds and derive 12 burn rules plus Watchdog. It also carries the prior pinned F1 diagnostic.

Windows command:

```powershell
uv run --offline --no-project --python 3.12 --with-editable '.[dev]' --with aiohttp --with prometheus-client --with psutil -- python -m pytest -q -ra
```

Raw full-suite output:

```text
........................................................................ [ 41%]
......................................s................................. [ 83%]
.............................                                            [100%]
=========================== short test summary info ===========================
SKIPPED [1] tests\test_monitoring.py:101: promtool unavailable
172 passed, 1 skipped in 12.07s
```

Twenty fresh subprocess runs of `python -m pytest tests/test_f1_generalization.py tests/test_f1_sweep_gate.py tests/test_f1_curves.py -q`: all 20 returned zero, each reported `19 passed` (380 passes total). Per-run seconds: 0.71, 0.71, 0.70, 0.68, 0.69, 0.71, 0.67, 0.72, 0.68, 0.73, 0.69, 0.80, 0.69, 0.78, 0.74, 0.74, 0.81, 0.71, 0.73, 0.72.

## Open / decisions for B and Harshit

1. Review the production exclusion policy and service-demand formulation; no B approval received yet.
2. TTFT remains unreliable and is not acceptable for an F2/F4 production gate. More shape-aware queueing/prefill modeling needs clean repeat evidence; do not silently adopt this candidate as validated.
3. One throughput fold fails despite the pooled pass. Four shapes on one shared device are insufficient to establish arbitrary-shape or workload generalization.
4. Clean repeated and open-loop measurements, knee-specific errors, OOD splits, interval coverage and sharpness remain unverified. No confidence intervals are fabricated from these single-run rows.
5. promtool is unavailable; skipped validation is not a pass. Harshit must approve any merge. Queue-ready status is unchanged.


## Local Linux full suite

Run in the laptop's Kali WSL2, Python 3.12.7, using the existing isolated Linux dependency directory. No DGX or remote execution.

```text
........................................................................ [ 41%]
......................................s................................. [ 83%]
.............................                                            [100%]
=========================== short test summary info ============================
SKIPPED [1] tests/test_monitoring.py:101: promtool unavailable
172 passed, 1 skipped in 41.52s
```
