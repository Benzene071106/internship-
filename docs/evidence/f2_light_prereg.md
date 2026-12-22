# F2 at light load: plan for tier H

Written before any tier H cell was run. It is not queued: it needs an approved GPU slot of about 2.5 hours after J7 and J8. Predictions are MODELED, collected values will be MEASURED.

## Why

The targets we use are 3 s and 5 s for TTFT p95 and 50 ms and 100 ms for inter-token latency (`configs/slos.yaml`). They are met or missed at 5% to 40% of the KV capacity. Every clean F2 test so far, J7 included, starts at 50% and uses targets of 10 s and more.

Below 50% the only data is the 8 December sweep on a shared GPU. Its margins are so wide that [F2 v4](f2_v4_prereg.md) answers BORDERLINE for almost every TTFT question there: in the simulation TTFT p95 sits near 3.7 s over a wide range of loads, between the two targets. **Until this test is run, F2 cannot help with the targets it was built for.**

## Run

Tier H: 30 cells, 6 shapes at loads 0.05, 0.1, 0.2, 0.3 and 0.4, seed 67, shuffled, with the server settings of tier F. None of the shapes was measured before or belongs to a planned test.

```bash
python3 -m b200.f1_clean_sweep --tier H --gpu-index 0 --port 8000 --max-seqs 2048 --allocation <id> --out <dir>
python3 scripts/f2_light_score.py <dir> --json-out <dir>/f2_light_score.json   # once, when COMPLETE
```

The run is INVALID under the same rules as tier F.

## How it is scored

Three shapes set the light-load margins with the v4 rule (largest and smallest measured over simulated ratio). The other three test them. The split is fixed here. 15 test cells give 30 measured values and 60 judgements. PASS needs all four:

1. **Covered:** at least 28 of 30 values at or below the upper estimate.
2. **No wrong PASS.**
3. **Accurate when decided:** at least 95% of PASS and RISKY answers are right.
4. **Useful:** at least half of the judgements are not BORDERLINE, and at least one is PASS.

If it passes, these margins replace the light-load ones in `configs/f2_v4.json`. If it fails, they do not.

If the simulator is unbiased and wrong by 3% to 10% per cell, this plan passes about three times in four. Margins from only 15 cells are the weak point.

## Simulated values for a startup KV cache of 443,536 tokens

| Prompt | Output | Load | Clients | Role | TTFT p95 (s) | ITL p95 (ms) |
|---:|---:|---:|---:|---|---:|---:|
| 448 | 384 | 0.05 | 27 | sets margins | 2.46 | 16 |
| 448 | 384 | 0.1 | 53 | sets margins | 3.86 | 27 |
| 448 | 384 | 0.2 | 107 | sets margins | 3.94 | 47 |
| 448 | 384 | 0.3 | 160 | sets margins | 3.66 | 43 |
| 448 | 384 | 0.4 | 213 | sets margins | 3.90 | 71 |
| 1408 | 256 | 0.05 | 13 | sets margins | 3.36 | 29 |
| 1408 | 256 | 0.1 | 27 | sets margins | 3.40 | 43 |
| 1408 | 256 | 0.2 | 53 | sets margins | 3.47 | 76 |
| 1408 | 256 | 0.3 | 80 | sets margins | 3.54 | 98 |
| 1408 | 256 | 0.4 | 107 | sets margins | 4.24 | 111 |
| 1920 | 128 | 0.05 | 11 | sets margins | 3.66 | 47 |
| 1920 | 128 | 0.1 | 22 | sets margins | 3.70 | 76 |
| 1920 | 128 | 0.2 | 43 | sets margins | 3.76 | 156 |
| 1920 | 128 | 0.3 | 65 | sets margins | 3.83 | 232 |
| 1920 | 128 | 0.4 | 87 | sets margins | 5.62 | 322 |
| 704 | 96 | 0.05 | 28 | test | 2.22 | 35 |
| 704 | 96 | 0.1 | 55 | test | 3.73 | 94 |
| 704 | 96 | 0.2 | 111 | test | 3.82 | 184 |
| 704 | 96 | 0.3 | 166 | test | 2.40 | 118 |
| 704 | 96 | 0.4 | 222 | test | 2.49 | 153 |
| 1088 | 576 | 0.05 | 13 | test | 2.08 | 18 |
| 1088 | 576 | 0.1 | 27 | test | 3.65 | 24 |
| 1088 | 576 | 0.2 | 53 | test | 3.72 | 39 |
| 1088 | 576 | 0.3 | 80 | test | 3.80 | 53 |
| 1088 | 576 | 0.4 | 107 | test | 3.87 | 63 |
| 2048 | 448 | 0.05 | 9 | test | 1.23 | 18 |
| 2048 | 448 | 0.1 | 18 | test | 1.33 | 21 |
| 2048 | 448 | 0.2 | 36 | test | 1.91 | 39 |
| 2048 | 448 | 0.3 | 53 | test | 2.54 | 47 |
| 2048 | 448 | 0.4 | 71 | test | 3.39 | 56 |
