# Engine simulator preregistration: tier F (J7) and tier G (J8)

Written and committed before any tier F or tier G cell was run or read. Predictions are MODELED, collected values will be MEASURED. Each tier is scored once by `scripts/engine_sim_score.py <sweepdir> --json-out <sweepdir>/engine_sim_score.json`, on the frozen constants in `enginesim/core.py`. Nothing changes after a value is read. A failure stands.

## What the constants were fitted on

- The time per step: 680 steps rebuilt from the 18 December fairness logs, and the unaligned steps above 6,600 tokens in the same logs.
- Cost of context, of generation-only steps and of taking requests in: the same logs plus the 8 December sweep, without its two suspect points.
- **No constant was fitted on the 65 cells of tiers A, C and E.** The median error there is 3.8% (F1: 22.4%). This is still weaker than a blind test: the cost per token of context was added after seeing that the first versions read too low on those cells. Tiers F and G are the blind test.

## Verdicts

| Tier | Cells | PASS if the median TTFT p95 error is at most |
|---|---:|---:|
| F: five new shapes, fixed number in flight | 25 | 10% |
| G: random arrivals, the four historical shapes | 20 | 20% |

The ten sealed tier G cells are not opened or predicted here.

## What I expect

- **Tier F: PASS**, with a median error between 4% and 8%. Single cells near KV capacity can miss by 30% or more.
- **Tier G: uncertain.** (256, 512) at 7.46 requests per second sits on an edge: with four arrival seeds the simulator gives 0.8, 0.9, 73.8 and 76.4 s. The measurement can land on either side. The table uses the arrival seed of the run (61).
- On one older real run with random arrivals, not used for fitting (256:64, 10 requests per second, 30 s), the simulator gave a TTFT p95 of 0.19 s and the measurement was 0.15 s.

## Predictions for a startup KV cache of 443,536 tokens

Tier F:

| Prompt | Output | Load | Clients or requests/s | Predicted TTFT p95 (s) |
|---:|---:|---:|---:|---:|
| 2048 | 576 | 0.5 | 85 | 5.61 |
| 2048 | 576 | 0.75 | 127 | 10.48 |
| 2048 | 576 | 1.0 | 169 | 15.32 |
| 2048 | 576 | 1.5 | 254 | 62.59 |
| 2048 | 576 | 2.0 | 339 | 75.81 |
| 384 | 640 | 0.5 | 217 | 3.97 |
| 384 | 640 | 0.75 | 325 | 4.65 |
| 384 | 640 | 1.0 | 433 | 6.96 |
| 384 | 640 | 1.5 | 650 | 13.32 |
| 384 | 640 | 2.0 | 867 | 127.16 |
| 1024 | 448 | 0.5 | 151 | 5.11 |
| 1024 | 448 | 0.75 | 226 | 8.43 |
| 1024 | 448 | 1.0 | 301 | 13.62 |
| 1024 | 448 | 1.5 | 452 | 64.43 |
| 1024 | 448 | 2.0 | 603 | 94.68 |
| 1792 | 192 | 0.5 | 112 | 6.54 |
| 1792 | 192 | 0.75 | 168 | 9.96 |
| 1792 | 192 | 1.0 | 224 | 17.03 |
| 1792 | 192 | 1.5 | 335 | 42.87 |
| 1792 | 192 | 2.0 | 448 | 58.85 |
| 768 | 256 | 0.5 | 217 | 5.56 |
| 768 | 256 | 0.75 | 325 | 9.92 |
| 768 | 256 | 1.0 | 433 | 15.29 |
| 768 | 256 | 1.5 | 650 | 58.75 |
| 768 | 256 | 2.0 | 867 | 73.04 |

Tier G:

| Prompt | Output | Load | Clients or requests/s | Predicted TTFT p95 (s) |
|---:|---:|---:|---:|---:|
| 256 | 64 | 0.2 | 5.45 | 0.10 |
| 256 | 64 | 0.4 | 10.9 | 0.15 |
| 256 | 64 | 0.6 | 16.35 | 0.29 |
| 256 | 64 | 0.8 | 21.8 | 2.72 |
| 256 | 64 | 0.9 | 24.53 | 2.71 |
| 256 | 512 | 0.2 | 2.49 | 0.08 |
| 256 | 512 | 0.4 | 4.97 | 0.15 |
| 256 | 512 | 0.6 | 7.46 | 76.41 |
| 256 | 512 | 0.8 | 9.94 | 175.48 |
| 256 | 512 | 0.9 | 11.19 | 193.56 |
| 2048 | 64 | 0.2 | 1.01 | 0.62 |
| 2048 | 64 | 0.4 | 2.02 | 1.07 |
| 2048 | 64 | 0.6 | 3.02 | 1.32 |
| 2048 | 64 | 0.8 | 4.03 | 2.18 |
| 2048 | 64 | 0.9 | 4.54 | 32.39 |
| 2048 | 512 | 0.2 | 0.64 | 0.48 |
| 2048 | 512 | 0.4 | 1.28 | 0.83 |
| 2048 | 512 | 0.6 | 1.93 | 1.23 |
| 2048 | 512 | 0.8 | 2.57 | 43.82 |
| 2048 | 512 | 0.9 | 2.89 | 73.60 |
