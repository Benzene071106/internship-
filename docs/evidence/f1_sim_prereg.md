# F1 v2 preregistration: is the error band honest on J7 and J8?

Written and committed before any J7 (tier F) or J8 (tier G) cell was run or read. Predictions are MODELED, collected values will be MEASURED. Each run is scored once with `scripts/f1_sim_band_score.py <sweepdir>`. Nothing changes after a value is read. A failure stands.

## What F1 v2 is

`twin/f1_sim.py` answers "what will TTFT p95 be?" for a fixed number of requests in flight or for a rate of random arrivals. It runs the [engine simulator](../engine_sim.md), whose point predictions have [their own test](engine_sim_prereg.md). This document tests only what F1 adds: the band. The frozen F1 v1 lock and its J8 test are unchanged.

## What is known before the run

On the 65 cells of tiers A, C and E the median error is 3.8%, against 22.4% for F1 v1. **This is not a blind result:** those cells were seen while the simulator was built. The band comes from the same cells: the middle 90% of measured over predicted lies between 0.92 and 1.45.

A correction for prompt, output and load was tried and dropped. With each shape left out in turn it raised the median error from 3.8% to 6.9%.

For random arrivals, F1 reports the median of 16 arrival sequences. The band runs from the luckiest to the unluckiest sequence, widened by 0.92 and 1.45. Seven of the 20 cells below span more than a factor of four. A wide band is easy to hit, so those cells say little about accuracy. They do say that the outcome near capacity depends on luck.

## Verdict

| Run | PASS if at least | Cells |
|---|---:|---:|
| J7, tier F | 21 inside the band | 25 |
| J8, tier G | 16 inside the band | 20 |

The ten sealed J8 cells are neither opened nor predicted.

## What I expect

J7: close to the bar, because a 90% band taken from cells that were already seen is usually too narrow. J8: uncertain. The band does not cover an error in the simulator's idea of where overload starts, and prompts of 256 tokens lie outside the 384 to 2048 of the 65 cells.

## Predictions for a startup KV cache of 443,536 tokens

J7, fixed number in flight:

| Prompt | Output | Clients or requests/s | TTFT p95 (s) | Band (s) |
|---:|---:|---:|---:|---:|
| 2048 | 576 | 85 | 5.61 | 5.17 to 8.14 |
| 2048 | 576 | 127 | 10.48 | 9.64 to 15.19 |
| 2048 | 576 | 169 | 15.32 | 14.09 to 22.21 |
| 2048 | 576 | 254 | 62.59 | 57.59 to 90.76 |
| 2048 | 576 | 339 | 75.81 | 69.75 to 109.93 |
| 384 | 640 | 217 | 3.97 | 3.65 to 5.75 |
| 384 | 640 | 325 | 4.65 | 4.28 to 6.74 |
| 384 | 640 | 433 | 6.96 | 6.40 to 10.09 |
| 384 | 640 | 650 | 13.32 | 12.25 to 19.31 |
| 384 | 640 | 867 | 127.16 | 116.99 to 184.39 |
| 1024 | 448 | 151 | 5.11 | 4.71 to 7.42 |
| 1024 | 448 | 226 | 8.43 | 7.75 to 12.22 |
| 1024 | 448 | 301 | 13.62 | 12.53 to 19.75 |
| 1024 | 448 | 452 | 64.43 | 59.28 to 93.43 |
| 1024 | 448 | 603 | 94.68 | 87.11 to 137.29 |
| 1792 | 192 | 112 | 6.54 | 6.02 to 9.48 |
| 1792 | 192 | 168 | 9.96 | 9.16 to 14.44 |
| 1792 | 192 | 224 | 17.03 | 15.67 to 24.69 |
| 1792 | 192 | 335 | 42.87 | 39.44 to 62.16 |
| 1792 | 192 | 448 | 58.85 | 54.14 to 85.33 |
| 768 | 256 | 217 | 5.56 | 5.12 to 8.07 |
| 768 | 256 | 325 | 9.92 | 9.13 to 14.39 |
| 768 | 256 | 433 | 15.29 | 14.06 to 22.17 |
| 768 | 256 | 650 | 58.75 | 54.05 to 85.18 |
| 768 | 256 | 867 | 73.04 | 67.20 to 105.91 |

J8, random arrivals:

| Prompt | Output | Clients or requests/s | TTFT p95 (s) | Band (s) |
|---:|---:|---:|---:|---:|
| 256 | 64 | 5.45 | 0.10 | 0.09 to 0.16 |
| 256 | 64 | 10.9 | 0.14 | 0.12 to 0.24 |
| 256 | 64 | 16.35 | 0.29 | 0.22 to 0.43 |
| 256 | 64 | 21.8 | 2.67 | 2.27 to 5.09 |
| 256 | 64 | 24.53 | 3.99 | 2.45 to 11.59 |
| 256 | 512 | 2.49 | 0.07 | 0.05 to 0.12 |
| 256 | 512 | 4.97 | 0.14 | 0.12 to 0.23 |
| 256 | 512 | 7.46 | 27.08 | 0.60 to 115.44 |
| 256 | 512 | 9.94 | 174.82 | 81.31 to 276.81 |
| 256 | 512 | 11.19 | 193.72 | 163.05 to 292.46 |
| 2048 | 64 | 1.01 | 0.65 | 0.55 to 1.17 |
| 2048 | 64 | 2.02 | 1.09 | 0.78 to 1.69 |
| 2048 | 64 | 3.02 | 1.29 | 1.09 to 2.09 |
| 2048 | 64 | 4.03 | 1.64 | 1.38 to 15.57 |
| 2048 | 64 | 4.54 | 18.83 | 2.25 to 63.55 |
| 2048 | 512 | 0.64 | 0.61 | 0.43 to 1.22 |
| 2048 | 512 | 1.28 | 0.85 | 0.59 to 1.50 |
| 2048 | 512 | 1.93 | 1.22 | 1.00 to 1.99 |
| 2048 | 512 | 2.57 | 38.03 | 24.83 to 89.53 |
| 2048 | 512 | 2.89 | 61.69 | 40.85 to 120.52 |
