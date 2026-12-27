# F2 v4 for random arrivals: plan for tier G (J8)

Written and committed before any tier G cell was run or read. Predictions are MODELED, collected values will be MEASURED. J8 was planned for F1 (open-loop test, PR 190). This plan scores F2 on the same cells and needs no extra GPU time. Scored once. A failure stands.

## Why

In the closed-loop tests all clients start in the same instant and send again the moment they get an answer. That opening burst alone pushes the simulated TTFT p95 to about 3.7 s even at light load. Real users arrive at random, and then the same server answers in 0.1 to 1.5 s until it runs out of capacity. **For the 3 s and 5 s targets in `configs/slos.yaml` this is the F2 test that matters most.**

## The rule

A change gives `rate_per_s` instead of `concurrency`. v4 simulates random arrivals at 95%, 100% and 105% of that rate, each with four seeds that are not the seed of the run. The lower estimate comes from the smallest p95 and the upper from the largest 97th percentile. No random-arrival measurement exists to set margins, so it takes the widest v4 margins (light load: 0.76 and 1.769 for TTFT, 0.973 and 1.655 for inter-token latency).

## Pass marks (all four)

20 cells (the four historical shapes at five rates), two metrics, two targets each: 40 values, 80 judgements. The two sealed shapes are not opened or predicted.

`python scripts/f2_rate_score.py <sweepdir> --json-out <sweepdir>/f2_rate_score.json`, once, when COMPLETE.

1. **Covered:** at least 38 of 40 values are at or below the upper estimate.
2. **No wrong PASS.**
3. **Accurate when decided:** at least 95% of PASS and RISKY answers are right.
4. **Useful:** at most 32 of 80 answers are BORDERLINE.

`status` in `configs/f2_v4.json` covers both kinds of load. It becomes PASS only when the J7 plan and this one both pass.

## Estimates for a startup KV cache of 443,536 tokens

| Prompt | Output | Requests/s | TTFT p95 (s) | 3 s | 5 s | ITL p95 (ms) | 50 ms | 100 ms |
|---:|---:|---:|---:|---|---|---:|---|---|
| 256 | 64 | 5.45 | 0.07 to 0.19 | PASS | PASS | 16 to 29 | PASS | PASS |
| 256 | 64 | 10.9 | 0.10 to 0.34 | PASS | PASS | 21 to 45 | PASS | PASS |
| 256 | 64 | 16.35 | 0.17 to 0.68 | PASS | PASS | 38 to 150 | BORDERLINE | BORDERLINE |
| 256 | 64 | 21.8 | 1.58 to 6.53 | BORDERLINE | BORDERLINE | 698 to 1768 | RISKY | RISKY |
| 256 | 64 | 24.53 | 2.03 to 21.65 | BORDERLINE | BORDERLINE | 897 to 1764 | RISKY | RISKY |
| 256 | 512 | 2.49 | 0.04 to 0.19 | PASS | PASS | 15 to 28 | PASS | PASS |
| 256 | 512 | 4.97 | 0.10 to 0.29 | PASS | PASS | 21 to 43 | PASS | PASS |
| 256 | 512 | 7.46 | 0.26 to 144.85 | BORDERLINE | BORDERLINE | 80 to 589 | RISKY | BORDERLINE |
| 256 | 512 | 9.94 | 67.32 to 334.41 | RISKY | RISKY | 396 to 828 | RISKY | RISKY |
| 256 | 512 | 11.19 | 130.13 to 355.57 | RISKY | RISKY | 441 to 852 | RISKY | RISKY |
| 2048 | 64 | 1.01 | 0.40 to 1.64 | PASS | PASS | 27 to 65 | BORDERLINE | PASS |
| 2048 | 64 | 2.02 | 0.66 to 2.14 | PASS | PASS | 51 to 137 | RISKY | BORDERLINE |
| 2048 | 64 | 3.02 | 0.92 to 2.60 | PASS | PASS | 87 to 343 | RISKY | BORDERLINE |
| 2048 | 64 | 4.03 | 1.08 to 10.37 | BORDERLINE | BORDERLINE | 318 to 1344 | RISKY | RISKY |
| 2048 | 64 | 4.54 | 1.85 to 106.84 | BORDERLINE | BORDERLINE | 683 to 1604 | RISKY | RISKY |
| 2048 | 512 | 0.64 | 0.35 to 1.38 | PASS | PASS | 17 to 38 | PASS | PASS |
| 2048 | 512 | 1.28 | 0.54 to 2.02 | PASS | PASS | 26 to 63 | BORDERLINE | PASS |
| 2048 | 512 | 1.93 | 0.80 to 3.03 | BORDERLINE | PASS | 38 to 257 | BORDERLINE | BORDERLINE |
| 2048 | 512 | 2.57 | 11.34 to 108.66 | RISKY | RISKY | 171 to 340 | RISKY | RISKY |
| 2048 | 512 | 2.89 | 35.58 to 180.15 | RISKY | RISKY | 180 to 333 | RISKY | RISKY |

## Limits

The simulator was never compared with random arrivals beyond one 30-second run. Fixed lengths, one kind of request at a time, one GPU and one model.
