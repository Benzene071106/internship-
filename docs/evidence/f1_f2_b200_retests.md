# F1 and F2 on ten more B200 shapes

Two runs on one B200 (Qwen3-32B-FP8, vLLM 0.11.1), each with five shapes never measured before and 25 cells. Measured values are MEASURED, predictions and bounds are MODELED. Each test was preregistered and scored once.

| Test | Run | Result | Preregistration |
|---|---|---|---|
| F1, second confirmation | 19 Dec 2026, `onerun-20f4408` | **PASS.** Median TTFT p95 error 21.24% (bar 30%) | [Plan](one_run_prereg.md) |
| F2 calibrated bound (v1) | same run | **FAIL.** 21 of 25 cells covered (bar 23) | [Plan](one_run_prereg.md) |
| F2 v2 | 21 Dec 2026, `j5-6d9bf46` | **FAIL.** 22 of 25 cells covered (bar 23). Found INVALID on 23 December: [somebody else used the GPU](j5_shared_gpu.md) | [Plan](f2_v2_prereg.md) |

**The F2 upper bound has now failed twice on shapes it had not seen.** F2 v3 is [preregistered](f2_v3_prereg.md) and has not been run. Until it passes, treat an F2 PASS as unproven.

## What F2 got right and wrong

| | v1 (targets 3 s and 5 s) | v2 (targets 10 s and 20 s) |
|---|---:|---:|
| Covered cells | 21/25 | 22/25 |
| Approved a change that breached its target | 0 | 0 |
| Approvals at or below KV capacity | 0 | 16 |
| Rejected without need, out of non-breaches | 2/2 | 5/21 |
| Median bound over measured (bar 1.6) | 1.29 | 1.305 |

v2 approved 16 changes and none of them breached. v1 approved nothing, so its zero says little. The misses are bounds that were too low, mostly in overload. All three v2 misses are the shapes with the longest outputs, which is what v3 models.

F1's median hides a pattern: it over-predicts at light load, by 30% to 70% at half capacity, and is best near full capacity. On the second run its median error was 24.75%, which was reported for information and was not a test.

## Not covered here

The F3 results from the 19 December run and the two follow-up F3 tests are not in this repository yet. Their files are on the DGX. One GPU, one model and one configuration throughout.

## Every cell, 19 December (tier C)

| Prompt | Output | Concurrency | Load | Measured p95 (s) | F1 predicted (s) | F1 error (%) | F2 upper bound (s) | Covered |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1024 | 64 | 204 | 0.50 | 6.25 | 8.80 | 40.7 | 8.80 | yes |
| 1024 | 64 | 306 | 0.75 | 11.13 | 12.13 | 9.0 | 12.72 | yes |
| 1024 | 64 | 408 | 1.00 | 18.87 | 15.30 | 18.9 | 19.30 | yes |
| 1024 | 64 | 611 | 1.50 | 35.47 | 39.73 | 12.0 | 51.72 | yes |
| 1024 | 64 | 816 | 2.00 | 52.38 | 64.40 | 22.9 | 65.68 | yes |
| 1280 | 640 | 116 | 0.50 | 4.50 | 8.71 | 93.7 | 8.71 | yes |
| 1280 | 640 | 173 | 0.75 | 9.28 | 11.91 | 28.3 | 12.48 | yes |
| 1280 | 640 | 231 | 1.00 | 14.07 | 14.98 | 6.5 | 18.89 | yes |
| 1280 | 640 | 347 | 1.50 | 61.08 | 43.07 | 29.5 | 56.03 | **no** |
| 1280 | 640 | 463 | 2.00 | 91.71 | 71.17 | 22.4 | 72.59 | **no** |
| 1792 | 384 | 102 | 0.50 | 6.97 | 9.08 | 30.2 | 9.08 | yes |
| 1792 | 384 | 153 | 0.75 | 11.59 | 12.50 | 7.9 | 13.11 | yes |
| 1792 | 384 | 204 | 1.00 | 16.62 | 15.76 | 5.2 | 19.87 | yes |
| 1792 | 384 | 306 | 1.50 | 52.62 | 42.65 | 18.9 | 55.51 | yes |
| 1792 | 384 | 408 | 2.00 | 66.65 | 69.54 | 4.3 | 70.93 | yes |
| 512 | 128 | 347 | 0.50 | 5.70 | 9.69 | 70.1 | 9.69 | yes |
| 512 | 128 | 520 | 0.75 | 11.52 | 13.33 | 15.7 | 13.97 | yes |
| 512 | 128 | 693 | 1.00 | 16.14 | 16.75 | 3.8 | 21.13 | yes |
| 512 | 128 | 1040 | 1.50 | 46.04 | 46.60 | 1.2 | 60.65 | yes |
| 512 | 128 | 1387 | 2.00 | 60.46 | 76.45 | 26.4 | 77.98 | yes |
| 768 | 384 | 193 | 0.50 | 4.82 | 8.94 | 85.6 | 8.94 | yes |
| 768 | 384 | 289 | 0.75 | 8.50 | 12.27 | 44.3 | 12.86 | yes |
| 768 | 384 | 385 | 1.00 | 13.35 | 15.40 | 15.3 | 19.41 | yes |
| 768 | 384 | 578 | 1.50 | 63.27 | 44.55 | 29.6 | 57.98 | **no** |
| 768 | 384 | 771 | 2.00 | 93.58 | 73.70 | 21.2 | 75.18 | **no** |

## Every cell, 21 December (tier E)

| Prompt | Output | Concurrency | Load | Measured p95 (s) | F1 predicted (s) | F1 error (%) | F2 upper bound (s) | Covered |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1152 | 128 | 173 | 0.50 | 6.54 | 9.12 | 39.6 | 9.12 | yes |
| 1152 | 128 | 260 | 0.75 | 9.76 | 12.59 | 29.0 | 13.21 | yes |
| 1152 | 128 | 347 | 1.00 | 21.20 | 15.91 | 24.9 | 21.60 | yes |
| 1152 | 128 | 520 | 1.50 | 39.65 | 42.05 | 6.1 | 65.71 | yes |
| 1152 | 128 | 694 | 2.00 | 54.88 | 68.33 | 24.5 | 96.89 | yes |
| 1536 | 576 | 105 | 0.50 | 6.82 | 8.90 | 30.5 | 8.90 | yes |
| 1536 | 576 | 158 | 0.75 | 9.30 | 12.26 | 31.9 | 12.90 | yes |
| 1536 | 576 | 210 | 1.00 | 22.65 | 15.38 | 32.1 | 20.86 | **no** |
| 1536 | 576 | 315 | 1.50 | 89.84 | 43.10 | 52.0 | 67.36 | **no** |
| 1536 | 576 | 421 | 2.00 | 77.58 | 71.08 | 8.4 | 100.80 | yes |
| 2048 | 256 | 96 | 0.50 | 6.67 | 8.89 | 33.4 | 8.89 | yes |
| 2048 | 256 | 144 | 0.75 | 11.67 | 12.25 | 5.0 | 12.85 | yes |
| 2048 | 256 | 193 | 1.00 | 18.61 | 15.58 | 16.3 | 21.16 | yes |
| 2048 | 256 | 289 | 1.50 | 45.94 | 40.89 | 11.0 | 63.90 | yes |
| 2048 | 256 | 386 | 2.00 | 61.10 | 66.47 | 8.8 | 94.25 | yes |
| 384 | 256 | 347 | 0.50 | 6.96 | 8.82 | 26.7 | 8.82 | yes |
| 384 | 256 | 520 | 0.75 | 11.73 | 12.09 | 3.0 | 12.68 | yes |
| 384 | 256 | 693 | 1.00 | 13.29 | 15.17 | 14.1 | 20.58 | yes |
| 384 | 256 | 1040 | 1.50 | 48.02 | 45.35 | 5.6 | 70.87 | yes |
| 384 | 256 | 1387 | 2.00 | 89.54 | 75.53 | 15.6 | 107.11 | yes |
| 640 | 512 | 193 | 0.50 | 6.61 | 8.25 | 24.8 | 8.25 | yes |
| 640 | 512 | 289 | 0.75 | 7.10 | 11.29 | 58.9 | 11.85 | yes |
| 640 | 512 | 385 | 1.00 | 11.11 | 14.15 | 27.3 | 19.20 | yes |
| 640 | 512 | 578 | 1.50 | 54.59 | 42.72 | 21.7 | 66.76 | yes |
| 640 | 512 | 771 | 2.00 | 125.78 | 71.30 | 43.3 | 101.10 | **no** |

The values come from [`f2_v3_dev_cells.csv`](f2_v3_dev_cells.csv), read from the sweep files on the DGX. They are rounded to three decimals there, so a recomputed score can differ in the last digit.
