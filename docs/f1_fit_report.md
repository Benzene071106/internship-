# F1 TTFT generalization audit

**Official fixed gate (n=30): PASS (candidate, awaiting clean-data confirmation).** Client TTFT p95 outer LOSO median APE is **25.92%** against the unchanged **30%** limit.

**Knee-aware readout: NOT DECISIVE.** Overall median APE **25.92%**, knee median APE **35.50%**, and nominal interval coverage **85.7%** over 7 knee points.

**Locked candidate for clean confirmation:** `chunk-log-queue` under procedure `nested-prefill-queue-v1`. The [deployment lock](../configs/f1_deployment_lock.json) records its frozen settings. The official result evaluates fold-local selection. The deployment model was chosen by inner validation on all provisional training shapes and still needs independent evidence. The locked family has 37.54% pooled outer APE in the fixed-family diagnostic.

The n=22 scoring sensitivity yielded **49.49% median APE**. Without 256:64, the median error exceeds the 30% reference.

The trial ledger contains **26 documented variants**, including 20 earlier and 6 new in 1 round. A nested selector is a procedure and adds no variant.

Selection uses only inner leave-one-training-shape-out client TTFT p95 median APE. Exact loss ties favor the simpler candidate. With no exact tie, a candidate within one percentage point of the best inner loss can take precedence if its inner knee APE is at most 30%. The diagnostic 256:64 shape remains in eligible training and outer scoring. Its inner validation errors stay outside selection, as in the prior audit. Outer outcomes are reported after selection and never choose a variant or a parameter.

Sweep source `13158109e3cef666a2817c5668676605a99ae36c`. Prior evaluation `018bcec`. The historical 2048:64 rows at c=256 and c=384 are excluded from all fitting and scoring. The n=22 sensitivity only masks 256:64 at scoring, reusing the n=30 predictions. The knee definition remains 0.5 <= concurrency / KV capacity <= 2.

## New variants and nested result

| Variant | Outer n=30 APE | Sensitivity n=22 APE | Knee APE | Nominal knee interval coverage | Status |
|---|---:|---:|---:|---:|---|
| chunk-log | 36.70% (n=30) | 36.70% (n=22) | 22.92% (n=7) | 100.0% | FAIL |
| chunk-log-queue | 37.54% (n=30) | 35.73% (n=22) | 22.08% (n=7) | 85.7% | FAIL |
| prefill-queue-additive | 66.81% (n=30) | 72.37% (n=22) | 89.10% (n=7) | 100.0% | FAIL |
| p50-shape-tail | 29.15% (n=30) | 43.06% (n=22) | 45.19% (n=7) | 100.0% | PASS (candidate, awaiting clean-data confirmation) |
| p50-queue-shape-tail | 43.52% (n=30) | 51.86% (n=22) | 48.78% (n=7) | 85.7% | FAIL |
| p50-components-shape-tail | 55.04% (n=30) | 53.37% (n=22) | 80.78% (n=7) | 100.0% | FAIL |
| nested-prefill-queue-v1 | 25.92% (n=30) | 49.49% (n=22) | 35.50% (n=7) | 85.7% | PASS (candidate, awaiting clean-data confirmation) |

## Inner selections by outer holdout

| Held-out shape | Inner-selected variant | Inner median APE | Inner knee APE | Outer APE |
|---|---|---:|---:|---:|
| p2048_o512 | chunk-log | 38.48% | 11.25% | 35.84% (n=8) |
| p2048_o64 | p50-queue-shape-tail | 43.78% | 42.22% | 40.66% (n=6) |
| p256_o512 | p50-queue-shape-tail | 37.43% | 53.32% | 53.15% (n=8) |
| p256_o64 | p50-shape-tail | 35.47% | 52.89% | 13.98% (n=8) |

## Earlier trials

The 17 earlier fixed grid settings are listed separately. Their outer diagnostic scores do not enter the new selector. Three earlier model forms are listed below them.

| Earlier setting | Outer APE | Sensitivity APE | Knee APE |
|---|---:|---:|---:|
| isotonic-pchip | 54.60% (n=30) | 43.37% (n=22) | 51.21% (n=7) |
| kv-isotonic-pchip | 42.96% (n=30) | 42.06% (n=22) | 51.05% (n=7) |
| kv-pchip-queue (queue=0.5) | 42.27% (n=30) | 41.37% (n=22) | 44.63% (n=7) |
| kv-pchip-queue (queue=1) | 42.90% (n=30) | 42.00% (n=22) | 44.63% (n=7) |
| kv-pchip-queue (queue=2) | 42.21% (n=30) | 41.31% (n=22) | 44.63% (n=7) |
| shape-log (ridge=0.1) | 47.11% (n=30) | 46.90% (n=22) | 44.97% (n=7) |
| shape-log (ridge=1) | 45.87% (n=30) | 41.60% (n=22) | 42.69% (n=7) |
| shape-log (ridge=10) | 54.29% (n=30) | 56.60% (n=22) | 47.26% (n=7) |
| shape-log-queue (ridge=0.1, queue=0.5) | 44.19% (n=30) | 43.01% (n=22) | 44.20% (n=7) |
| shape-log-queue (ridge=0.1, queue=1) | 33.25% (n=30) | 30.34% (n=22) | 42.89% (n=7) |
| shape-log-queue (ridge=0.1, queue=2) | 32.19% (n=30) | 31.63% (n=22) | 36.65% (n=7) |
| shape-log-queue (ridge=1, queue=0.5) | 43.78% (n=30) | 42.67% (n=22) | 45.95% (n=7) |
| shape-log-queue (ridge=1, queue=1) | 32.90% (n=30) | 30.21% (n=22) | 44.46% (n=7) |
| shape-log-queue (ridge=1, queue=2) | 31.86% (n=30) | 29.83% (n=22) | 38.16% (n=7) |
| shape-log-queue (ridge=10, queue=0.5) | 38.90% (n=30) | 52.71% (n=22) | 53.00% (n=7) |
| shape-log-queue (ridge=10, queue=1) | 33.28% (n=30) | 34.96% (n=22) | 40.14% (n=7) |
| shape-log-queue (ridge=10, queue=2) | 28.33% (n=30) | 30.75% (n=22) | 40.68% (n=7) |
| Main original piecewise curve | 47.27% (n=30) | 41.71% (n=22) | 49.56% (n=7) |
| Prior pre-KV shape log fit | 43.16% (n=25) | 43.83% (n=17) | 65.49% (n=5) |
| Earlier direct TTFT service-demand model | 45.65% (historical pre-KV n=25) | Unavailable | Unavailable |

Earlier nested selection returned 34.60% overall, 48.65% in the n=22 sensitivity and 56.91% at the knee. The rejected direct service-demand trial was documented without per-row outputs, so its sensitivity and knee scores cannot be reconstructed here.

## Mechanisms and evidence limits

The new variants use prompt work per 8192-token batch, monotone load terms, and optional queue delay from excess concurrency divided by training-only service rate. Measured waiting calibrates queue scale. Measured prefill and running batch calibrate the additive prefill component. The p50 variants fit a shape-dependent p95/p50 ratio. Predictions consume concurrency, token counts and the supplied KV capacity only.

Knee intervals come from the 5th and 95th percentiles of log residuals on inner training-shape holdouts. Seven knee observations across three shapes leave coverage uncertain. The provisional shared-GPU sweep has already informed model design. Clean closed-loop repeats and open-loop transfer remain unverified.

Regenerate the report from the repository root with the checked-in lock:

    python -m twin.f1_nested --report-out docs/f1_fit_report.md
