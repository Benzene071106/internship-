# F1 v2 and the engine simulator on J9 (tier H): plan

Written on 24 December 2026, before any tier H cell was run. J9's own plan is about [F2 v4](f2_new_shapes_prereg.md). This one adds two questions to the same 12 cells and needs no GPU time. Predictions are MODELED, collected values will be MEASURED. Scored once. Nothing changes after a value is read, and a failure stands. F1 v2, its band and the simulator are frozen as they were for J7 and J8.

## Why

F1 v2's band passed [J7 and J8](f1_sim_prereg.md) exactly at the limit: 21 of 25 and 16 of 20 cells inside. J8 used four shapes that had helped to fit the simulator. J9 has random arrivals on three shapes that were never measured.

## Pass marks

| Question | PASS if |
|---|---|
| F1 v2's band: does it hold the measured TTFT p95? | at least 10 of 12 cells are inside |
| Simulator: how far off is its TTFT p95? | the median error is at most 20%, the limit of [J8](engine_sim_prereg.md) |

The two verdicts are separate, and F2 v4's verdict does not depend on them.

**The band's test here is weak, and a pass must be reported that way.** A band that really holds 80% of cells passes 10 of 12 more than half the time (56%). One that holds 90% passes 89% of the time. In 7 of the 12 cells the upper end is more than 4 times the lower end, so they are easy to hit. The scorer shows the narrow ones apart. A larger sweep in the college holiday (job j11) is meant to decide with more cells.

## How the numbers are made

- **Band:** `twin/f1_sim.py`, from the luckiest to the unluckiest of 16 arrival sequences, widened by 0.92 and 1.45. It does not know the arrival times of the run.
- **Simulator:** the same arrival times that the run uses (seed 67), so luck does not count as an error.

If the simulator were the real server, about 98% of the cells would lie inside the band (10 other arrival sequences for each cell). Misses therefore point to the simulator and not to luck.

## Score

Once, on the folder that `b200.clean_cells` builds under the [cell rule](cell_rule_amendment.md):

```bash
python3 scripts/f1_new_shapes_score.py ~/sweeps/cells-j9 --json-out ~/f1_j9_score.json
```

The scorer refuses a sweep that is not COMPLETE, that has an invalid or missing cell, or whose GPU memory moved.

## Predictions for a startup KV cache of 443,536 tokens

| Prompt | Output | Kind | Clients or requests/s | Simulated TTFT p95 (s) | Band (s) |
|---:|---:|---|---:|---:|---:|
| 704 | 96 | random | 4.39 | 0.40 | 0.29 to 0.65 |
| 704 | 96 | random | 7.31 | 1.05 | 0.71 to 3.88 |
| 704 | 96 | random | 10.23 | 31.86 | 13.35 to 92.87 |
| 704 | 96 | random | 13.16 | 27.86 | 11.25 to 78.87 |
| 1088 | 576 | random | 1.4 | 0.36 | 0.31 to 0.66 |
| 1088 | 576 | random | 2.33 | 0.58 | 0.41 to 0.96 |
| 1088 | 576 | random | 3.25 | 40.81 | 0.97 to 66.85 |
| 1088 | 576 | random | 4.19 | 89.85 | 74.18 to 171.07 |
| 1920 | 128 | random | 1.59 | 0.90 | 0.57 to 2.78 |
| 1920 | 128 | random | 2.65 | 2.23 | 1.01 to 3.30 |
| 1920 | 128 | random | 3.7 | 13.34 | 2.18 to 27.16 |
| 1920 | 128 | random | 4.76 | 29.84 | 11.15 to 84.37 |

## Limits

12 cells, three shapes, one GPU, one model, fixed lengths, one kind of request at a time, beside another tenant's memory.
