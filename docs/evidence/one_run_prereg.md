# One-run preregistration: F1 second confirmation, F2 calibrated bound, F3 on a second server config

Written and committed on 19 December 2026 while the run was in progress. The run started at 12:53 IST from `main` at `20f4408` (output `~/sweeps/onerun-20f4408` on the DGX). Before this commit, no measurement from the run had been read. The only look at the run was a GPU utilisation and memory view on the dashboard, which shows the run is alive and nothing about any cell. All three tests below are scored once. No threshold, rule or knot is changed after any new data is read.

Status labels: predictions are MODELED, collected values are MEASURED.

## What the run collects

One vLLM server (Qwen3-32B-FP8, vLLM 0.11.1, one B200, `max_num_seqs=2048`, the same settings as the F1 clean confirmation). On that server:

- **Tier C grid:** 25 cells. Shapes (512,128), (768,384), (1024,64), (1280,640), (1792,384), none measured before. Load ratios 0.5, 0.75, 1.0, 1.5, 2.0 of the startup KV capacity. One seed (31). Shuffled order.
- **F3 coalitions:** floods 150, 350 and 600, all 7 coalitions, 3 repeats, after the grid.

A run is INVALID for any test if its manifest is not `COMPLETE`, a cell is invalid, the prefix-cache check fails, or another process used the GPU in the run window. F3 is also INVALID if its phase status is not `complete`, any tenant had under 95% served, or the server log does not show `max_num_seqs` 2048.

## Test 1: F1 second confirmation

Same rule as the [first confirmation](f1_clean_confirmation.md), applied to the 25 tier C cells with the frozen lock `configs/f1_deployment_lock.json` and no refit. PASS only if the median absolute percentage error of client TTFT p95 is at most 30% pooled and at most 30% in the knee region (realized c/KV from 0.5 to 2.0).

## Test 2: F2 calibrated upper bound

F2 uses the F1 point prediction and an upper bound that is a multiple of it. The current factor is about 2 to 2.4 times, which is why the backtest issued no PASS. The calibration below is frozen on the 30 cells of the first confirmation and tested on the 25 new cells.

**Calibration data.** The ratio actual over predicted TTFT p95 for each of the 30 cells of `docs/evidence/f1_clean_confirmation.json`, grouped by nominal load ratio. The largest ratio in each group is 0.757 (load 0.5), 0.953 (0.75), 1.146 (1.0), 1.184 (1.5) and 0.927 (2.0).

**Rule.** The upper bound is the F1 point prediction multiplied by U(load). U is linear in realized c/KV between these knots, and each knot is the largest observed ratio times 1.10, never below 1.0:

| Realized c/KV | 0.5 | 0.75 | 1.0 | 1.5 | 2.0 |
|---|---:|---:|---:|---:|---:|
| U | 1.000 | 1.048 | 1.261 | 1.302 | 1.020 |

Realized c/KV sits slightly off the nominal ratio (for example 0.498 or 2.002), so loads from 0.49 to 2.01 use the nearest end knot. Outside that range there is no calibrated bound and no PASS.

**Verdicts.** For each SLO target (3 s and 5 s), the verdict is PASS if the upper bound is at most the target, else RISKY. Cells with realized c/KV above 1.01 are always RISKY, as in the existing F2 rule, so they are judged only on the coverage and sharpness measures below. The 1% allowance covers cells whose realized load is 1.00 plus rounding.

**F2 PASS requires all of:**

1. **Coverage:** at least 23 of the 25 measured TTFT p95 values are at or below their upper bound.
2. **No missed breaches:** across cells with realized c/KV at most 1, no PASS verdict where the measured value exceeds the SLO target.
3. **Useful:** across the same cells, at most half of the non-breach judgements are RISKY, and at least one PASS is issued. If fewer than 5 non-breach judgements exist, this condition is INCONCLUSIVE.
4. **Sharp:** median of upper bound over measured is at most 1.6 over all 25 cells.

The scorer also reports the old upper bound on the same cells for comparison. It does not change the verdict.

Scorer: `scripts/one_run_score.py` (F1 second confirmation and F2), `scripts/f3_interference_check.py` (F3). Both were written and tested on synthetic inputs before any cell value was read. The two edits above (load tolerance and the 1% allowance) were made before reading any new data, after writing the scorer showed the original wording left realized loads of 0.498 or 2.002 undefined.

## Test 3: F3 interference on a second server config

Same three conditions as [v2](f3_interference_v2_prereg.md), with the server cap now 2048 and fresh floods 150, 350 and 600. PASS needs all three conditions at all three floods:

1. The top aggressor for victim AIML is the same in measured and modeled results.
2. Modeled AIML rise from the measured top aggressor is within 0.5 to 2.0 times the measured rise.
3. The top aggressor for victim OPS is the same in measured and modeled results.

**Predictions (MODELED, seconds)**, computed offline on 19 December 2026 with the unchanged model, `scripts/f3_interference_check.py --predict-only --floods 150 350 600 --server-cap 2048`:

| Flood | AIML from CSE | OPS from CSE | OPS from AIML | AIML solo | CSE solo | OPS solo |
|---:|---:|---:|---:|---:|---:|---:|
| 150 | 1.28 | 2.95 | 0.78 | 4.11 | 5.41 | 1.01 |
| 350 | 3.64 | 4.54 | 2.27 | 4.11 | 6.97 | 1.01 |
| 600 | 5.12 | 5.27 | 1.84 | 4.11 | 9.22 | 1.01 |

The model predicts CSE as the top aggressor for both victims at all three floods. These values come from the local fit (mechanism `mech-14a40585db`); the DGX scorer rebuilds the mechanism itself and gave a different ID with the same predictions to two decimals in v2. The scored values are the DGX ones.

## Known limits, stated before the data

- One GPU, one model, one vLLM configuration. Shapes are new but the hardware is not.
- Light-load solo TTFT is over-predicted by the F1 model, and F3 inherits that. At flood 150 the rises are small, so condition 2 compares small numbers and is noisy.
- The F2 knots come from 6 cells per load ratio. The calibration is a small-sample rule, so a pass shows the rule held on 25 new cells, not that its coverage is exactly 90%.
- If any test fails it stays failed. No rule is adjusted afterwards.
