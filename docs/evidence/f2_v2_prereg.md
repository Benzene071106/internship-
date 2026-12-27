# F2 v2 preregistration: calibrated upper bound re-tested on five new shapes

Written and committed before any tier E cell was run or read. Status labels: predictions are MODELED, collected values are MEASURED. The test is scored once. No knot, target, bar or shape is changed after any tier E value is read. A failure stands.

## Why a second test exists

The [one-run F2 test](one_run_prereg.md) FAILED on 19 December 2026 (scored once, `~/sweeps/onerun-20f4408`): coverage 21 of 25 (bar 23), no missed breaches, 'useful' not judgeable, sharp. What the scored values show:

- All 15 cells with realized c/KV at most 1.0 were covered. All 4 misses were at load 1.5 or 2.0 (p1280_o640 and p768_o384 at both loads; actual over predicted 1.27 to 1.42). F2 never issues PASS above c/KV 1.01, so those misses did not change any verdict, but they count in the coverage bar.
- The 3 s and 5 s targets were infeasible for this grid: measured TTFT p95 at light load was already 4.5 to 6.3 s, so almost no judgement was a non-breach and 'useful' could not be judged.
- The cause of the overload misses is not established. Two of five shapes (the two with the largest outputs among the one-run shapes except p1792_o384) missed; the data cannot separate output length from concurrency.

This is a revised test designed after seeing a failure. It is exploratory in design and confirmatory only in that the five shapes below have never been measured.

## What changes from the one-run test, and what does not

**Changed (frozen here):**

1. **Knots.** Refit with the same method, on all 55 cells measured so far (30 first-confirmation cells and 25 one-run cells): each knot is the largest observed actual over predicted ratio at that nominal load, times 1.10, rounded up to three decimals and never below 1.0.

| Nominal load | 0.5 | 0.75 | 1.0 | 1.5 | 2.0 |
|---|---:|---:|---:|---:|---:|
| Largest observed ratio | 0.7676 | 0.953 | 1.2333 | 1.4202 | 1.2888 |
| Knot U | 1.000 | 1.049 | 1.357 | 1.563 | 1.418 |

   The one-run ratios were computed from the printed cell values rounded to two decimals, so the largest ratios are good to about 0.005. The knots above are the frozen values whatever the rounding.
2. **SLO targets.** 10 s and 20 s instead of 3 s and 5 s, chosen because the first pair cannot be met by any cell of this grid. This is a change to the test after a failure and is stated as such.
3. **Shapes.** Five shapes inside the validated region (prompt 256 to 2048, output 64 to 640) that appear in no earlier sweep: (384,256), (640,512), (1152,128), (1536,576), (2048,256).

**Unchanged:** the frozen F1 model and lock (`configs/f1_deployment_lock.json`), the interpolation and load tolerance, the loads (0.5, 0.75, 1.0, 1.5, 2.0 of startup KV), and every bar below.

## Run

Tier E: 25 cells (5 shapes x 5 loads), seed 53, shuffled, on one vLLM server (Qwen3-32B-FP8, vLLM 0.11.1, one B200, `max_num_seqs=2048`, the same settings as tiers C and D). With startup KV 443,536 the highest concurrency is 1,387. A run is INVALID if the manifest is not `COMPLETE`, any cell is invalid, the prefix-cache check fails, or another process used the GPU in the run window. Launch: `python3 -m b200.f1_clean_sweep --tier E --gpu-index 0 --port 8000 --max-seqs 2048 --allocation <id> --out <dir>`. About 25 cells x 5 minutes.

## Verdict (all four required)

Computed by `scripts/f2_v2_score.py` through the same `f2_verdict` as the one-run test:

1. **Coverage:** at least 23 of the 25 measured TTFT p95 values are at or below their upper bound (predicted x U(load)).
2. **No missed breaches:** across cells with realized c/KV at most 1.01, no PASS verdict where the measured value exceeds the target (10 s or 20 s).
3. **Useful:** across those cells, at most half of the non-breach judgements are RISKY, and at least one PASS is issued. INCONCLUSIVE if fewer than 5 non-breach judgements exist.
4. **Sharp:** median of upper bound over measured is at most 1.6 over all 25 cells.

PASS needs all four. `python scripts/f2_v2_score.py <sweepdir> --json-out <sweepdir>/f2_v2_score.json` is run once after the manifest is COMPLETE.

## Predictions (MODELED, TTFT p95 seconds, startup KV 443,536)

| Shape | 0.5 | 0.75 | 1.0 | 1.5 | 2.0 |
|---|---:|---:|---:|---:|---:|
| (384,256) | 8.82 | 12.09 | 15.17 | 45.35 | 75.53 |
| (640,512) | 8.25 | 11.29 | 14.15 | 42.72 | 71.30 |
| (1152,128) | 9.12 | 12.59 | 15.91 | 42.05 | 68.33 |
| (1536,576) | 8.90 | 12.26 | 15.38 | 43.10 | 71.08 |
| (2048,256) | 8.89 | 12.25 | 15.58 | 40.89 | 66.47 |

Concurrencies at the five loads: (384,256) 347, 520, 693, 1040, 1387; (640,512) 193, 289, 385, 578, 771; (1152,128) 173, 260, 347, 520, 694; (1536,576) 105, 158, 210, 315, 421; (2048,256) 96, 144, 193, 289, 386. The scorer rebuilds predictions from the realized values; these are for the record.

## Known limits, stated before the data

- One GPU, one model, one vLLM configuration. Five shapes, so a pass shows the rule held on five more shapes, not that it holds everywhere.
- The knots come from 11 shapes and 55 cells. At load 1.5 and 2.0 the largest ratios came from two shapes, so those knots are the weakest.
- The overload misses in the one-run test are unexplained. If the same two-shape pattern repeats, the rule fails again and stays failed.
- F2's operating region is c/KV at most 1.01. The coverage bar still counts overload cells, as before.
- F3 is not retested here: its failure is a model change, not a rerun.
