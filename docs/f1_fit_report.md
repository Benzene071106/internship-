# F1 TTFT generalization audit

**Fixed gate: FAIL — 34.60% pooled outer LOSO median TTFT p95 APE against 30%.**

**Headline:** overall median APE **34.60%** · knee median APE **56.91%** · knee interval coverage **57.1%**.

**Knee-aware readout: FAIL.** The readout requires both an official PASS and a measured knee median APE at or below 30%.

Inputs: published results/sweep CSVs at `13158109e3cef666a2817c5668676605a99ae36c`. Client-side streaming TTFT p95 is the measured outcome. The archived inputs are a provisional closed-loop sweep on a shared GPU with eight scheduled levels per shape. This is an analysis of existing data.

## 1. Diagnose the current models

Main's original piecewise fits are reproduced as written. Its LOSO estimate averages the other per-shape models and uses each training shape's KV boundary in prediction. The earlier review alternative (a6027d9) fits log TTFT and accepts pre-KV rows only. Its historical 43.16% pooled median came from 25 pre-KV points. The new gate also scores eligible beyond-KV points, so compare the pre-KV columns for a like-for-like regime check.

The flat 4.7–5.0 s band for 256:64 at c=32–512 is in the server histogram field. Its client-stream p95 varies from 3.31 to 5.02 s there, alongside non-monotone throughput. Treat the shape as possibly contaminated or client-bound. Keep it in training and scoring under the same rules, report its results separately, and omit only its inner validation loss from hyperparameter and model selection. The cause of the anomaly remains unknown.

| Shape / regime | n | Main fit APE | Main LOSO APE | Prior log fit APE | Prior log LOSO APE |
|---|---:|---:|---:|---:|---:|
| p2048_o512 / pre-KV | 4 | 23.62% | 26.41% | 28.15% | 74.97% |
| p2048_o512 / beyond-KV | 4 | 12.71% | 61.93% | - | - |
| p2048_o64 / pre-KV | 5 | 16.44% | 36.04% | 22.34% | 41.56% |
| p2048_o64 / beyond-KV | 1 | 0.00% | 30.24% | - | - |
| p256_o512 / pre-KV | 8 | 25.50% | 107.16% | 33.15% | 43.50% |
| p256_o64 / pre-KV | 8 | 18.74% | 239.69% | 41.40% | 27.25% |
| Pooled / pre-KV | 25 | 20.22% | 43.57% | 32.35% | 43.16% |
| Pooled / beyond-KV | 5 | 11.81% | 57.27% | - | - |

In the historical sweep, the prior log fit has large errors at low concurrency for 2048:512, near the knee for 2048:64, and at c=16 and c=512 for 256:64. In-sample values were used for fitting.

## 2. Variants and validation

- **isotonic-pchip** is the System Pipeline baseline. Fit each training shape's raw concurrency with isotonic regression then monotone PCHIP, clip to observed endpoints and average curves in LOSO.
- **kv-isotonic-pchip** pools by concurrency / KV capacity with the same monotone smoother.
- **kv-pchip-queue** fits a monotone curve through the knee and adds an estimate of queue time from excess concurrency divided by training-only service rate.
- **shape-log** fits log TTFT using concurrency / KV capacity, prompt size, output size, capacity and a beyond-KV slope.
- **shape-log-queue** adds an explicit queue term in seconds to the predicted positive pre-KV response. Training beyond-KV rows contribute to the log residual fit.

For each outer shape, inner leave-one-training-shape-out validation chooses the ridge penalty from 0.1, 1, 10 and queue multiplier from 0.5, 1, 2 when applicable. A fixed-family row uses that inner grid for its own family. Nested selection also chooses the family in the inner loop and is the only selection procedure judged for the final verdict. It does not select the lowest retrospective outer score. Training service rates use the median request-equivalent throughput (output tokens/s divided by output tokens/request) at the highest two available pre-KV levels of each training shape. No measured test-row throughput enters prediction.

Intervals use the 5th/95th percentiles of signed log(actual/predicted) residuals from training-shape holdouts at the selected setting. Coverage is the fraction of observations inside the interval; sharpness is mean interval width in seconds. With at most three calibration shapes, these are nominal 90% intervals, without a coverage guarantee.

Each cell reports median APE / interval coverage / mean width. Knee-region points have 0.5 ≤ concurrency/KV ≤ 2, across both regimes. OOD means an unseen shape. The ID estimate holds out all repeats of one level but retains other levels from that shape.


### Ranked by overall error

| Variant | Outer LOSO (OOD) | Pre-KV | Beyond KV | Knee region | 256:64 only |
|---|---|---|---|---|---|
| shape-log-queue | 34.60% / 86.7% / 24.2s (n=30) | 30.40% / 88.0% / 9.4s (n=25) | 60.74% / 80.0% / 97.9s (n=5) | 56.91% / 57.1% / 22.9s (n=7) | 22.63% / 87.5% / 6.4s (n=8) |
| Nested selection | 34.60% / 86.7% / 44.6s (n=30) | 30.40% / 88.0% / 15.3s (n=25) | 66.20% / 80.0% / 191.2s (n=5) | 56.91% / 57.1% / 36.9s (n=7) | 22.63% / 87.5% / 6.4s (n=8) |
| kv-pchip-queue | 42.21% / 90.0% / 34.1s (n=30) | 44.63% / 88.0% / 9.8s (n=25) | 37.75% / 100.0% / 155.7s (n=5) | 44.63% / 100.0% / 33.7s (n=7) | 43.62% / 75.0% / 4.0s (n=8) |
| kv-isotonic-pchip | 42.96% / 86.7% / 77.0s (n=30) | 44.63% / 84.0% / 18.7s (n=25) | 33.72% / 100.0% / 368.5s (n=5) | 51.05% / 71.4% / 73.1s (n=7) | 43.62% / 87.5% / 4.3s (n=8) |
| isotonic-pchip | 54.60% / 86.7% / 85.4s (n=30) | 46.22% / 96.0% / 61.2s (n=25) | 76.15% / 40.0% / 206.6s (n=5) | 51.21% / 85.7% / 105.2s (n=7) | 265.12% / 87.5% / 68.9s (n=8) |
| shape-log | 59.58% / 80.0% / 42.7s (n=30) | 51.27% / 88.0% / 18.5s (n=25) | 78.22% / 40.0% / 163.4s (n=5) | 47.26% / 57.1% / 43.1s (n=7) | 54.66% / 87.5% / 5.7s (n=8) |

### Ranked by knee-region error

The knee-weighted score is the arithmetic mean of the per-shape median APEs within the knee region. Each represented shape receives equal weight. Shapes with zero knee points do not enter that mean. This score is a diagnostic and is not used for model selection.

Knee sample counts by shape: p2048_o512: 3, p2048_o64: 2, p256_o512: 2, p256_o64: 0. The sample is small.

| Variant | Knee median APE / coverage / width | Knee-weighted APE | Overall median APE |
|---|---|---:|---:|
| kv-pchip-queue | 44.63% / 100.0% / 33.7s (n=7) | 73.12% | 42.21% |
| shape-log | 47.26% / 57.1% / 43.1s (n=7) | 91.90% | 59.58% |
| kv-isotonic-pchip | 51.05% / 71.4% / 73.1s (n=7) | 76.99% | 42.96% |
| isotonic-pchip | 51.21% / 85.7% / 105.2s (n=7) | 350.94% | 54.60% |
| shape-log-queue | 56.91% / 57.1% / 22.9s (n=7) | 59.41% | 34.60% |
| Nested selection | 56.91% / 57.1% / 36.9s (n=7) | 55.53% | 34.60% |

No variant wins both rankings: best overall is shape-log-queue, Nested selection; best at the knee is kv-pchip-queue (ties at reported precision).
Nested selection is worse at the knee than kv-pchip-queue (56.91% versus 44.63%).

### Scoring sensitivity without 256:64 (n=22)

This view removes 256:64 from the scored set only. When that shape belonged to a training fold, it stays there, including in interval calibration. The inner objective still omits its validation loss. The predictions, intervals and selected settings are reused as generated. A training ablation would require new fits and is outside this reporting-only change.

| Variant | Outer LOSO sensitivity | Pre-KV | Beyond KV | Knee region | Shift vs full (pp) | 30% reference |
|---|---|---|---|---|---:|---|
| isotonic-pchip | 43.37% / 86.4% / 91.4s (n=22) | 40.48% / 100.0% / 57.6s (n=17) | 76.15% / 40.0% / 206.6s (n=5) | 51.21% / 85.7% / 105.2s (n=7) | -11.23 | FAIL |
| kv-isotonic-pchip | 42.06% / 86.4% / 103.4s (n=22) | 44.63% / 82.4% / 25.5s (n=17) | 33.72% / 100.0% / 368.5s (n=5) | 51.05% / 71.4% / 73.1s (n=7) | -0.90 | FAIL |
| kv-pchip-queue | 41.31% / 95.5% / 45.1s (n=22) | 44.63% / 94.1% / 12.6s (n=17) | 37.75% / 100.0% / 155.7s (n=5) | 44.63% / 100.0% / 33.7s (n=7) | -0.90 | FAIL |
| shape-log | 62.83% / 77.3% / 56.1s (n=22) | 51.27% / 88.2% / 24.6s (n=17) | 78.22% / 40.0% / 163.4s (n=5) | 47.26% / 57.1% / 43.1s (n=7) | +3.25 | FAIL |
| shape-log-queue | 44.08% / 86.4% / 30.6s (n=22) | 35.79% / 88.2% / 10.8s (n=17) | 60.74% / 80.0% / 97.9s (n=5) | 56.91% / 57.1% / 22.9s (n=7) | +9.48 | FAIL |
| Nested selection | 48.65% / 86.4% / 58.4s (n=22) | 35.79% / 88.2% / 19.4s (n=17) | 66.20% / 80.0% / 191.2s (n=5) | 56.91% / 57.1% / 36.9s (n=7) | +14.05 | FAIL |

256:64 contributes no knee points, so the sensitivity has the same knee results.
The nested-selection median shifts +14.05 percentage points (34.60% to 48.65%); its 30% reference verdict is FAIL (full-set verdict FAIL). The official gate uses all 30 points.

### In-distribution check and outer fold choices

In-distribution level holdouts (nested selection): **39.35% / 86.7% / 23.0s (n=30)**. ID knee subset: 42.04% / 85.7% / 17.1s (n=7). ID 256:64: 42.76% / 75.0% / 4.8s (n=8).

| OOD shape | Selected by inner CV | Median APE / coverage / width | Knee region |
|---|---|---|---|
| p2048_o512 | shape-log-queue (ridge=10, queue=0.5) | 63.47% / 87.5% / 44.0s (n=8) | 56.91% / 66.7% / 29.5s (n=3) |
| p2048_o64 | shape-log (ridge=0.1) | 34.92% / 100.0% / 142.8s (n=6) | 16.94% / 100.0% / 65.7s (n=2) |
| p256_o512 | shape-log-queue (ridge=0.1, queue=2) | 32.96% / 75.0% / 9.6s (n=8) | 92.75% / 0.0% / 19.1s (n=2) |
| p256_o64 | shape-log-queue (ridge=10, queue=2) | 22.63% / 87.5% / 6.4s (n=8) | - |

## 3. Per-level diagnostic and selected predictions

Prior means the earlier a6027d9 pre-KV model. Dashes mark predictions outside its scope. Main fit and prior fit are in-sample. The selected OOD estimate and interval never see the target shape.

| Shape | c | Regime | c/KV | Observed TTFT s | Main fit APE | Main LOSO APE | Prior fit APE | Prior LOSO APE | Selected OOD estimate [interval] s | OOD APE | ID APE |
|---|---:|---|---:|---:|---:|---:|---:|---:|---|---:|---:|
| p2048_o512 | 16 | pre | 0.086 | 1.956 | 48.24% | 14.23% | 9.81% | 67.55% | 3.28 [1.15, 10.54] | 67.78% | 7.80% |
| p2048_o512 | 32 | pre | 0.172 | 2.003 | 15.56% | 38.59% | 56.86% | 139.32% | 4.01 [1.41, 12.88] | 100.22% | 60.64% |
| p2048_o512 | 64 | pre | 0.343 | 3.736 | 31.69% | 3.32% | 27.40% | 82.38% | 5.07 [1.78, 16.29] | 35.79% | 26.92% |
| p2048_o512 | 128 | pre, knee | 0.686 | 10.681 | 5.17% | 43.57% | 28.89% | 13.17% | 6.56 [2.30, 21.06] | 38.59% | 32.44% |
| p2048_o512 | 192 | beyond, knee | 1.029 | 19.175 | 13.61% | 57.27% | - | - | 8.26 [2.90, 26.53] | 56.91% | 42.04% |
| p2048_o512 | 256 | beyond, knee | 1.372 | 52.976 | 15.24% | 49.56% | - | - | 16.18 [5.68, 51.94] | 69.46% | 39.80% |
| p2048_o512 | 384 | beyond | 2.059 | 81.511 | 11.81% | 66.58% | - | - | 32.00 [11.24, 102.76] | 60.74% | 59.65% |
| p2048_o512 | 512 | beyond | 2.745 | 141.527 | 2.94% | 80.39% | - | - | 47.83 [16.79, 153.58] | 66.20% | 22.43% |
| p2048_o64 | 16 | pre | 0.071 | 2.599 | 70.09% | 11.00% | 18.87% | 41.56% | 2.70 [1.14, 15.09] | 3.79% | 19.20% |
| p2048_o64 | 32 | pre | 0.142 | 2.633 | 16.11% | 6.78% | 16.33% | 14.28% | 3.98 [1.68, 22.28] | 51.27% | 32.37% |
| p2048_o64 | 64 | pre | 0.283 | 2.800 | 81.16% | 36.04% | 63.83% | 11.49% | 6.36 [2.68, 35.57] | 127.09% | 101.33% |
| p2048_o64 | 128 | pre, knee | 0.566 | 9.274 | 16.44% | 37.42% | 22.34% | 58.39% | 10.69 [4.51, 59.82] | 15.31% | 37.18% |
| p2048_o64 | 192 | pre, knee | 0.849 | 18.077 | 8.58% | 44.98% | 46.63% | 77.41% | 14.72 [6.20, 82.34] | 18.57% | 48.28% |
| p2048_o64 | 512 | beyond | 2.265 | 71.334 | 0.00% | 30.24% | - | - | 127.13 [53.57, 711.19] | 78.22% | 74.18% |
| p256_o512 | 16 | pre | 0.026 | 0.889 | 237.99% | 76.78% | 33.96% | 16.10% | 1.30 [0.75, 3.14] | 46.03% | 84.42% |
| p256_o512 | 32 | pre | 0.051 | 2.499 | 25.16% | 0.25% | 32.35% | 43.83% | 1.69 [0.97, 4.08] | 32.51% | 37.61% |
| p256_o512 | 64 | pre | 0.103 | 3.500 | 3.54% | 24.98% | 30.48% | 43.16% | 2.44 [1.40, 5.89] | 30.40% | 35.94% |
| p256_o512 | 128 | pre | 0.206 | 5.801 | 33.24% | 39.84% | 38.18% | 47.69% | 3.86 [2.22, 9.34] | 33.41% | 38.90% |
| p256_o512 | 192 | pre | 0.309 | 5.893 | 25.85% | 137.54% | 22.33% | 30.51% | 5.23 [3.01, 12.65] | 11.26% | 28.90% |
| p256_o512 | 256 | pre | 0.412 | 5.850 | 16.81% | 584.91% | 6.02% | 10.65% | 6.56 [3.77, 15.85] | 12.07% | 18.70% |
| p256_o512 | 384 | pre, knee | 0.618 | 4.421 | 32.55% | 1159.00% | 63.74% | 75.69% | 9.12 [5.25, 22.06] | 106.34% | 95.98% |
| p256_o512 | 512 | pre, knee | 0.823 | 6.478 | 5.80% | 999.92% | 37.65% | 65.49% | 11.61 [6.68, 28.07] | 79.15% | 74.78% |
| p256_o64 | 16 | pre | 0.011 | 0.430 | 579.44% | 271.43% | 171.50% | 254.56% | 2.27 [1.00, 5.25] | 427.10% | 368.99% |
| p256_o64 | 32 | pre | 0.021 | 3.310 | 9.60% | 22.95% | 50.30% | 36.90% | 2.43 [1.07, 5.62] | 26.68% | 53.88% |
| p256_o64 | 64 | pre | 0.043 | 3.455 | 9.37% | 28.99% | 32.51% | 16.44% | 2.71 [1.20, 6.27] | 21.59% | 44.32% |
| p256_o64 | 128 | pre | 0.086 | 4.549 | 25.07% | 81.75% | 26.55% | 10.72% | 3.17 [1.40, 7.35] | 30.20% | 41.20% |
| p256_o64 | 192 | pre | 0.129 | 4.620 | 20.22% | 207.95% | 9.96% | 8.82% | 3.56 [1.57, 8.24] | 22.92% | 25.23% |
| p256_o64 | 256 | pre | 0.172 | 5.018 | 21.02% | 704.51% | 2.60% | 17.60% | 3.90 [1.72, 9.02] | 22.35% | 16.82% |
| p256_o64 | 384 | pre | 0.257 | 3.986 | 13.33% | 1307.50% | 55.45% | 88.62% | 4.47 [1.97, 10.34] | 12.08% | 38.42% |
| p256_o64 | 512 | pre | 0.343 | 4.326 | 17.26% | 1560.98% | 71.10% | 109.41% | 4.95 [2.19, 11.46] | 14.48% | 57.73% |

## 4. Exclusions and rerun

- p2048_o64 at c=256: historical shared-GPU exclusion; diagnostic plot only.
- p2048_o64 at c=384: historical shared-GPU exclusion; diagnostic plot only.

The two suspect 2048:64 rows are excluded from every fit, inner fold, interval calibration and scored test. Their readings appear only in the [diagnostic plot](f1_suspect_points.svg). Nonsuspect beyond-KV rows stay in the new evaluation. This branch proposes a review alternative and retains the existing per-shape fitter and its public interface. Neither result establishes production generalization or acceptance of F2/F4.

Rerun the pinned published analysis from the repository root:

    python -m twin.f1_validation --report-out docs/f1_fit_report.md --plot-out docs/f1_suspect_points.svg

For clean reviewed closed-loop repeats, place one points_pN_oN.csv per shape in a separate folder. Preserve run IDs separately and include the original validity, capacity and client TTFT columns. Use the reviewed source hash or evidence identifier as --source-label:

    python -m twin.f1_validation --input-glob "clean/points_*.csv" --source-label CLEAN_RUN_COMMIT --report-out clean/f1.md --plot-out clean/f1_suspect_points.svg

The suspect shape/levels stay excluded until a reviewer clears them using clean repeats. Validate the frozen chosen method on a separate clean sweep and open-loop fit-traffic replay before proposing deployment. The clean command recalculates closed-loop LOSO and is not independent open-loop validation.
