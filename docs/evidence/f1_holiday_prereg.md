# F1 v2 and the engine simulator on the holiday sweep (tier J, job j11): plan

Written on 24 December 2026, before any tier J cell was run. Predictions are MODELED, collected values will be MEASURED. Scored once. Nothing changes after a value is read, and a failure stands. F1 v2, its band and the simulator are frozen as they were for J7 and J8.

## Why

F1 v2's band passed [J7 and J8](f1_sim_prereg.md) exactly at the limit: 21 of 25 and 16 of 20 cells inside. Together that is 37 of 45, or 82%. The band was made to hold the middle 90%. So few cells cannot tell a 90% band from an 80% one. This sweep has twice as many.

## Run

F1 and F2 share one sweep. `scripts/j11_draw.py` draws 18 shapes that nobody has measured, with a fixed seed: prompt 384 to 2048, output 64 to 640, any length. Each shape has six cells:

| Kind | Cells | Counts for F1 |
|---|---:|---|
| Random arrivals, at 0.2 to 1.0 of the highest simulated rate | 54 | yes |
| Fixed number of clients, load 0.5 to 2.0 | 36 | yes |
| Fixed number of clients, load 0.05 to 0.45 | 18 | no: outside the range of the band, shown only |

By the simulator, about 10 to 11 hours of GPU time. The run is judged [cell by cell](cell_rule_amendment.md), so disturbed cells are measured again.

## Pass marks

**Band: PASS if all three hold.**

1. At least 79 of the 90 counted cells are inside.
2. At least 44 of the 54 cells with random arrivals are inside.
3. At least 29 of the 36 cells with fixed clients are inside.

| If the band really holds this share of cells | it passes with a chance of |
|---:|---:|
| 80% | 4% |
| 82%, as in J7 and J8 | 9% |
| 85% | 28% |
| 90% | 81% |
| 95% | more than 99% |

The table treats cells as independent. Six cells share a shape, so the real chances are less sharp.

**Simulator: PASS if both hold,** with the limits of [J7 and J8](engine_sim_prereg.md): the median TTFT p95 error is at most 20% for random arrivals and at most 10% for fixed clients. It uses the arrival times of the run itself. F1's band does not know them and covers 16 other arrival sequences.

An undisturbed cell that fails by itself is not measured again. It counts as a miss for both.

## What a verdict means

- **PASS:** "On 18 new shapes the band held at least 79 of 90 cells", for this model, this server setting and this range of loads. It is not "90% guaranteed".
- **FAIL:** the band is too narrow or the simulator is off. F1 v2 may still show its band, but only with the measured share next to it. A wider band is a new version and needs its own blind test, because these cells will then have been seen.

## What I expect

**More likely FAIL than PASS.** The best guess for the true share is the 82% seen so far. The band was taken from cells that had been seen, and such a band is usually too narrow.

Two things are harder here than in J7 and J8. Prompt lengths are no longer multiples of 64, and steps whose token total is not a multiple of 4 may be slower ([alignment probe](align_probe_prereg.md)). And many cells lie close to overload, where the order of arrivals decides. In 19 of the 90 cells the upper end is more than 4 times the lower end. Those are easy to hit, so the scorer shows the other 71 apart.

If the simulator were the real server, 98% of the cells with random arrivals would be inside. Misses there point to the simulator and not to luck.

## Score

Once, on the folder that `b200.clean_cells` builds:

```bash
python3 scripts/f1_new_shapes_score.py ~/sweeps/cells-j11 --json-out ~/f1_j11_score.json
```

## Predictions for a startup KV cache of 443,536 tokens

| Prompt | Output | Kind | Clients or requests/s | Simulated TTFT p95 (s) | Band (s) |
|---:|---:|---|---:|---:|---:|
| 419 | 147 | random | 7.07 | 0.21 | 0.17 to 0.39 |
| 419 | 147 | random | 12.19 | 50.48 | 34.38 to 77.77 |
| 419 | 147 | random | 20.34 | 81.14 | 69.80 to 141.58 |
| 419 | 147 | light | 94 | 3.85 | 3.54 to 5.59 |
| 419 | 147 | fixed | 612 | 10.44 | 9.60 to 15.13 |
| 419 | 147 | fixed | 1152 | 42.70 | 39.29 to 61.92 |
| 425 | 80 | random | 5.65 | 0.16 | 0.14 to 0.27 |
| 425 | 80 | random | 12.66 | 2.29 | 1.62 to 12.78 |
| 425 | 80 | random | 19.77 | 35.11 | 8.48 to 59.73 |
| 425 | 80 | light | 121 | 3.93 | 3.62 to 5.70 |
| 425 | 80 | fixed | 746 | 13.09 | 12.04 to 18.98 |
| 425 | 80 | fixed | 1288 | 37.00 | 34.04 to 53.64 |
| 471 | 613 | random | 1.73 | 0.07 | 0.07 to 0.15 |
| 471 | 613 | random | 5.6 | 101.64 | 74.90 to 140.52 |
| 471 | 613 | random | 7.88 | 218.39 | 177.11 to 312.03 |
| 471 | 613 | light | 86 | 3.90 | 3.59 to 5.65 |
| 471 | 613 | fixed | 294 | 5.10 | 4.69 to 7.39 |
| 471 | 613 | fixed | 503 | 10.95 | 10.08 to 15.88 |
| 490 | 143 | random | 4.22 | 0.17 | 0.12 to 0.26 |
| 490 | 143 | random | 9.24 | 5.57 | 1.14 to 35.44 |
| 490 | 143 | random | 15.93 | 79.19 | 36.11 to 157.07 |
| 490 | 143 | light | 78 | 3.79 | 3.48 to 5.49 |
| 490 | 143 | fixed | 473 | 7.92 | 7.29 to 11.49 |
| 490 | 143 | fixed | 841 | 21.86 | 20.11 to 31.70 |
| 515 | 69 | random | 8.08 | 0.45 | 0.37 to 0.75 |
| 515 | 69 | random | 13.17 | 7.27 | 3.27 to 20.98 |
| 515 | 69 | random | 21.04 | 46.10 | 14.25 to 109.19 |
| 515 | 69 | light | 83 | 3.74 | 3.44 to 5.42 |
| 515 | 69 | fixed | 459 | 9.97 | 9.17 to 14.46 |
| 515 | 69 | fixed | 1470 | 50.47 | 46.43 to 73.17 |
| 534 | 427 | random | 2.78 | 0.20 | 0.19 to 0.38 |
| 534 | 427 | random | 5.42 | 0.84 | 0.57 to 70.95 |
| 534 | 427 | random | 9.39 | 236.36 | 153.04 to 313.56 |
| 534 | 427 | light | 68 | 0.99 | 0.91 to 1.43 |
| 534 | 427 | fixed | 444 | 9.97 | 9.17 to 14.46 |
| 534 | 427 | fixed | 579 | 17.07 | 15.71 to 24.75 |
| 570 | 82 | random | 7.11 | 0.46 | 0.35 to 0.79 |
| 570 | 82 | random | 11.92 | 20.08 | 6.70 to 47.02 |
| 570 | 82 | random | 18.72 | 33.62 | 18.04 to 101.79 |
| 570 | 82 | light | 304 | 2.55 | 2.34 to 3.69 |
| 570 | 82 | fixed | 342 | 5.61 | 5.16 to 8.14 |
| 570 | 82 | fixed | 946 | 28.44 | 26.17 to 41.24 |
| 593 | 512 | random | 2.04 | 0.21 | 0.18 to 0.36 |
| 593 | 512 | random | 6.86 | 166.97 | 128.53 to 233.40 |
| 593 | 512 | random | 7.94 | 235.90 | 155.89 to 335.96 |
| 593 | 512 | light | 139 | 3.88 | 3.57 to 5.63 |
| 593 | 512 | fixed | 292 | 6.55 | 6.02 to 9.49 |
| 593 | 512 | fixed | 433 | 11.01 | 10.13 to 15.96 |
| 606 | 540 | random | 3.83 | 0.36 | 0.31 to 0.79 |
| 606 | 540 | random | 5.0 | 72.04 | 44.72 to 108.34 |
| 606 | 540 | random | 7.6 | 244.39 | 158.35 to 351.07 |
| 606 | 540 | light | 44 | 2.28 | 2.09 to 3.30 |
| 606 | 540 | fixed | 355 | 8.47 | 7.80 to 12.29 |
| 606 | 540 | fixed | 626 | 86.19 | 79.29 to 124.97 |
| 624 | 389 | random | 4.21 | 0.36 | 0.32 to 0.65 |
| 624 | 389 | random | 5.31 | 14.00 | 0.80 to 69.64 |
| 624 | 389 | random | 7.7 | 183.31 | 113.76 to 250.39 |
| 624 | 389 | light | 48 | 3.89 | 3.58 to 5.64 |
| 624 | 389 | fixed | 376 | 9.41 | 8.66 to 13.65 |
| 624 | 389 | fixed | 816 | 114.63 | 105.46 to 166.21 |
| 711 | 113 | random | 6.1 | 0.56 | 0.53 to 1.38 |
| 711 | 113 | random | 9.47 | 26.74 | 16.40 to 90.85 |
| 711 | 113 | random | 14.32 | 60.82 | 34.65 to 100.87 |
| 711 | 113 | light | 183 | 3.97 | 3.65 to 5.76 |
| 711 | 113 | fixed | 396 | 9.48 | 8.73 to 13.75 |
| 711 | 113 | fixed | 828 | 43.18 | 39.72 to 62.61 |
| 853 | 271 | random | 3.28 | 0.41 | 0.35 to 0.89 |
| 853 | 271 | random | 5.83 | 62.16 | 33.62 to 100.13 |
| 853 | 271 | random | 6.57 | 74.82 | 46.94 to 132.57 |
| 853 | 271 | light | 133 | 2.77 | 2.55 to 4.01 |
| 853 | 271 | fixed | 289 | 8.51 | 7.82 to 12.33 |
| 853 | 271 | fixed | 677 | 67.22 | 61.84 to 97.46 |
| 913 | 67 | random | 4.7 | 0.56 | 0.52 to 1.41 |
| 913 | 67 | random | 7.52 | 2.60 | 2.00 to 16.90 |
| 913 | 67 | random | 10.19 | 81.65 | 13.25 to 124.64 |
| 913 | 67 | light | 189 | 4.30 | 3.96 to 6.24 |
| 913 | 67 | fixed | 446 | 20.06 | 18.46 to 29.09 |
| 913 | 67 | fixed | 793 | 44.29 | 40.74 to 64.22 |
| 931 | 551 | random | 1.96 | 0.36 | 0.31 to 0.71 |
| 931 | 551 | random | 4.1 | 77.91 | 47.82 to 153.40 |
| 931 | 551 | random | 6.12 | 157.80 | 111.20 to 264.55 |
| 931 | 551 | light | 77 | 3.69 | 3.39 to 5.35 |
| 931 | 551 | fixed | 230 | 8.52 | 7.83 to 12.35 |
| 931 | 551 | fixed | 341 | 15.38 | 14.15 to 22.30 |
| 1128 | 628 | random | 1.44 | 0.39 | 0.32 to 0.80 |
| 1128 | 628 | random | 2.59 | 0.62 | 0.53 to 1.71 |
| 1128 | 628 | random | 3.58 | 84.47 | 57.69 to 171.10 |
| 1128 | 628 | light | 109 | 4.67 | 4.30 to 6.77 |
| 1128 | 628 | fixed | 181 | 8.43 | 7.76 to 12.23 |
| 1128 | 628 | fixed | 346 | 33.83 | 31.13 to 49.06 |
| 1256 | 130 | random | 3.8 | 1.00 | 0.69 to 1.93 |
| 1256 | 130 | random | 4.87 | 26.35 | 2.09 to 31.15 |
| 1256 | 130 | random | 7.22 | 24.77 | 16.76 to 91.01 |
| 1256 | 130 | light | 85 | 3.75 | 3.45 to 5.44 |
| 1256 | 130 | fixed | 290 | 15.86 | 14.59 to 23.00 |
| 1256 | 130 | fixed | 481 | 39.88 | 36.69 to 57.83 |
| 1651 | 124 | random | 3.19 | 1.55 | 1.20 to 2.91 |
| 1651 | 124 | random | 4.08 | 16.08 | 2.38 to 50.17 |
| 1651 | 124 | random | 6.4 | 76.79 | 28.66 to 206.17 |
| 1651 | 124 | light | 43 | 3.24 | 2.99 to 4.70 |
| 1651 | 124 | fixed | 150 | 7.64 | 7.03 to 11.08 |
| 1651 | 124 | fixed | 265 | 19.54 | 17.98 to 28.34 |
| 1962 | 198 | random | 1.5 | 0.71 | 0.63 to 1.49 |
| 1962 | 198 | random | 3.05 | 2.44 | 1.98 to 25.46 |
| 1962 | 198 | random | 5.06 | 55.22 | 24.88 to 132.37 |
| 1962 | 198 | light | 40 | 2.84 | 2.61 to 4.11 |
| 1962 | 198 | fixed | 187 | 17.81 | 16.39 to 25.82 |
| 1962 | 198 | fixed | 284 | 29.08 | 26.76 to 42.17 |

## Limits

One GPU, one model, one server setting, fixed lengths, one kind of request at a time, beside another tenant's memory.
