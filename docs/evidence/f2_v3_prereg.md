# F2 v3 preregistration: a shape-aware calibrated upper bound, tested on five fresh shapes

Written and committed before any tier F cell was run or read. Status labels: predictions are MODELED, collected values are MEASURED. The test is scored once. No coefficient, margin, target, bar or shape is changed after any tier F value is read. A failure stands.

## Why a third test exists

The [F2 v2 test](f2_v2_prereg.md) FAILED on 21 December 2026 (scored once, `~/sweeps/j5-6d9bf46`, tag `j5-approved`): coverage 22 of 25 (bar 23), no missed breaches, useful, sharp (median upper over actual 1.305). The three misses (measured TTFT p95 over the bound; ratios are measured over the frozen F1 prediction):

| Shape | Load | Measured | Bound | Measured / F1 prediction | v2 factor |
|---|---:|---:|---:|---:|---:|
| (1536, 576) | 1.0 | 22.65 s | 20.86 s | 1.47 | 1.357 |
| (1536, 576) | 1.5 | 89.84 s | 67.36 s | 2.08 | 1.563 |
| (640, 512) | 2.0 | 125.78 s | 101.10 s | 1.76 | 1.418 |

## What the 80 measured cells show

The three finished sweeps with F1 predictions (30 first-confirmation cells in tier A, 25 one-run cells in tier C, 25 J5 cells in tier E) are committed as [f2_v3_dev_cells.csv](f2_v3_dev_cells.csv). Tier A has each cell twice; averaging the pairs gives 65 independent cells of 13 shapes. Reproduce everything below with `python scripts/f2_v3_fit.py`.

- **Not noise.** The two replicates of a tier A cell differ by at most 0.037 in measured over predicted. J5 is not a run of bad luck.
- **Not contamination.** The GPU samples of all 25 J5 cells show one compute-application set, utilisation 100%, and no other tenant.
  *Corrected on 23 December: this is wrong. GPU memory shows somebody else during 18 of the 25 cells, see [J5](j5_shared_gpu.md). The rule and the bars for J7 are unchanged.*
- **The cause is the v2 rule, not the F1 model.** v2 used one factor per load, set from the largest ratio seen in 55 cells of 8 shapes. The ratio depends on the shape. At load 1.5 and 2.0 its log correlates with log output length at 0.85 and 0.78 across the 13 shapes (longer outputs, larger underprediction). At load 1.0 it correlates with log prompt length at 0.57. J5's shapes had longer outputs and prompts than most of the 8 shapes behind the v2 factors, so a load-only factor from those 8 was too small.
- **Check of this reading.** Fitting the v2 rule (factor = largest ratio per load, times 1.10) on tiers A and C and scoring tier E reproduces the three real J5 misses exactly.
- Output length and concurrency are not fully separable in this grid, because concurrency at a given load falls as total tokens rise. The data support "output length drives the overload misses"; they do not prove the mechanism.

## What changes from v2, and what does not

**Changed (frozen here):**

1. **The bound is shape-aware.** Bound = F1 prediction x U(load, prompt, output). For each nominal load, log U is the smallest line lying on or above log (measured / predicted) of all 65 cells (a linear program), times a margin:

| Nominal load | Feature x | Coefficients (a, b): log U = a + b x | Margin |
|---|---|---|---:|
| 0.5 | none | a = -0.2211 | 1.10 |
| 0.75 | none | a = -0.0299 | 1.10 |
| 1.0 | log(prompt / 1024) | a = 0.2881, b = 0.2452 | 1.10 |
| 1.5 | log(output / 256) | a = 0.4216, b = 0.3859 | 1.40 |
| 2.0 | log(output / 256) | a = 0.3096, b = 0.3723 | 1.40 |

   U is never below 1.0 and is interpolated linearly in load between the five values, as in the earlier tests (`scripts/f2_v3_score.py`). The margin is larger at overload because F2 issues PASS only at realized c/KV of at most 1.01: a loose overload bound changes no verdict, and the sharpness median is set mostly by the light-load cells.
2. **Shapes.** Five shapes inside the fit region (prompt 384 to 2048, output 64 to 640) that appear in no earlier sweep: (2048, 576), (384, 640), (1024, 448), (1792, 192), (768, 256). Two are corners of the region on purpose (long prompt with long output; short prompt with the longest output).
3. **Seed 59** (J5 used 53).

**Unchanged:** the frozen F1 model and lock (`configs/f1_deployment_lock.json`), the loads (0.5, 0.75, 1.0, 1.5, 2.0 of startup KV), the SLO targets 10 s and 20 s, the interpolation and load tolerance, the server settings, and every bar below.

## How the rule was chosen, and how far to trust that

Four feature sets (none; output at 1.5 and 2.0; prompt at 1.0 and output at 1.5 and 2.0; both features at loads 1.0 and above) and several margins were compared on the same 65 cells. This selection used the data it is scored on, so the out-of-sample numbers below are optimistic. Only tier F is confirmatory.

| Rule (margin 1.10 everywhere) | Leave-one-shape-out coverage | Median upper / measured | Missed breaches |
|---|---:|---:|---:|
| Load only (the v2 idea, 13 shapes) | 62 of 65 | 1.615 | 0 |
| Output at 1.5 and 2.0 | 62 of 65 | 1.408 | 0 |
| **Prompt at 1.0, output at 1.5 and 2.0** | 62 of 65 | 1.396 | 0 |
| Both features at 1.0 and above | 61 of 65 | 1.351 | 1 |

The frozen rule (the third row with margins 1.10 and 1.40) scores:

- leave-one-shape-out: 64 of 65 covered, median upper over measured 1.54, no missed breach;
- fitted on two tiers, scored on the third: tier E 24 of 25 (median 1.35), tier C 25 of 25 (1.54), tier A 14 of 15;
- the only misses: (384, 96) at load 1.0 (ratio 1.049, bound 1.000) and (1536, 576) at load 1.0 (ratio 1.473, bound 1.451). Neither is at overload.

## Run

Tier F: 25 cells (5 shapes x 5 loads), seed 59, shuffled, on one vLLM server (Qwen3-32B-FP8, vLLM 0.11.1, one B200, `max_num_seqs=2048`, the same settings as tiers C and E). With startup KV 443,536 the highest concurrency is 867. A run is INVALID if the manifest is not `COMPLETE`, any cell is invalid, the prefix-cache check fails, or another process used the GPU in the run window. Launch: `python3 -m b200.f1_clean_sweep --tier F --gpu-index 0 --port 8000 --max-seqs 2048 --allocation <id> --out <dir>`. About 25 cells x 5 minutes.

## Verdict (all four required; identical to v2)

Computed by `scripts/f2_v3_score.py` through the same `f2_verdict` as the earlier tests, with per-shape knots:

1. **Coverage:** at least 23 of the 25 measured TTFT p95 values are at or below their upper bound (predicted x U).
2. **No missed breaches:** across cells with realized c/KV at most 1.01, no PASS verdict where the measured value exceeds the target (10 s or 20 s).
3. **Useful:** across those cells, at most half of the non-breach judgements are RISKY, and at least one PASS is issued. INCONCLUSIVE if fewer than 5 non-breach judgements exist.
4. **Sharp:** median of upper bound over measured is at most 1.6 over all 25 cells.

PASS needs all four. `python scripts/f2_v3_score.py <sweepdir> --json-out <sweepdir>/f2_v3_score.json` is run once after the manifest is COMPLETE. The scorer also reports, as information only, the median upper over measured for cells at load 1.0 and below and for overload cells.

## Predictions (MODELED, frozen F1 TTFT p95 seconds, startup KV 443,536)

| Shape | 0.5 | 0.75 | 1.0 | 1.5 | 2.0 |
|---|---:|---:|---:|---:|---:|
| (384, 640) | 6.74 | 9.15 | 11.42 | 37.67 | 63.93 |
| (768, 256) | 9.34 | 12.84 | 16.13 | 45.36 | 74.60 |
| (1024, 448) | 8.96 | 12.29 | 15.43 | 44.01 | 72.63 |
| (1792, 192) | 8.91 | 12.28 | 15.54 | 40.56 | 66.04 |
| (2048, 576) | 8.98 | 12.32 | 15.47 | 42.58 | 69.71 |

Concurrencies at the five loads: (384, 640) and (768, 256) 217, 325, 433, 650, 867; (1024, 448) 151, 226, 301, 452, 603; (1792, 192) 112, 168, 224, 335, 448; (2048, 576) 85, 127, 169, 254, 339. The scorer rebuilds predictions from the realized values; these are for the record.

## Known limits, stated before the data

- One GPU, one model, one vLLM configuration. Five shapes, so a pass shows the rule held on five more shapes, not that it holds everywhere or outside prompt 384 to 2048 and output 64 to 640.
- The overload bound is loose by design: U reaches 3.04 at load 1.5 for output 640, and about 2.1 for output 256, where measured ratios have been near 1. The overload bound is informational. F2's operating region is c/KV at most 1.01.
- The load 1.5 and 2.0 lines are set by a few high-output cells. The largest measured ratio, 2.08, comes from one shape at one load.
- The median upper over measured (leave-one-shape-out 1.54) is close to the 1.6 bar. A fresh set heavy in long outputs could fail sharpness even if every cell is covered.
- Two corner shapes combine prompt and output lengths no earlier shape combined. They are the likeliest source of a miss.
- If this test fails, it stays failed. A further revision needs new data and a new preregistration.
- F3 is not retested here: its failure is a model change, not a rerun.
