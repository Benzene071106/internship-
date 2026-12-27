# F2 v4 preregistration: tier F (J7), scored next to v3

Written and committed before any tier F cell was run or read. Predictions are MODELED, collected values will be MEASURED. F2 v4 is scored once, on the same 25 cells as [F2 v3](f2_v3_prereg.md), which keeps its own plan and verdict. Nothing changes after a value is read. A failure stands. No extra GPU time is needed.

## Why a fourth version

v1 to v3 multiply the F1 prediction by a factor. F1 misses the shape of the problem (22% median error on the 65 measured cells), so the factor had to carry everything, and two of two DGX tests failed on overload cells. The [engine simulator](../engine_sim.md) has a 3.8% median error on the same cells, although it was seen against them while it was built.

What the remaining misses look like: in 59 of 65 cells the measurement is within 30% of the simulation or below it. The others are mostly cells where the p95 sits on the steep tail of the opening burst, when all clients start at once. For (384, 256) at load 0.75 the simulated p95 is 6.5 s and the slowest request takes 11.8 s. The measured p95 was 11.7 s. A few percent more requests in the tail move the p95 a lot.

## The rule (`twinloop/f2_v4.py`, margins in `configs/f2_v4.json`)

1. Simulate the proposed load and 5% less and more. Close to the KV limit a few requests flip the result.
2. Upper estimate: the largest simulated 97th percentile, times a margin. Lower estimate: the smallest simulated p95, times a margin.
3. **PASS** if the upper estimate meets the target. **RISKY** if even the lower estimate misses it. **BORDERLINE** in between: measure first.

Each margin is the largest (or smallest) measured over simulated ratio seen: 1.287 and 0.929 for TTFT at loads of 0.49 and more. Lighter loads and inter-token latency have only the 8 December sweep on a shared GPU, so their margins are wider and are **not tested by J7**.

## What the old data shows (not a DGX pass)

Each shape judged with margins from the other shapes, `python scripts/f2_v4_fit.py`, 20 TTFT targets from 3 to 60 s:

| | F2 v4, 65 clean cells |
|---|---:|
| Measured value at or below the upper estimate | 64 of 65 |
| Right when it says PASS or RISKY | 1062 of 1062 |
| Says BORDERLINE | 18.3% |
| Median upper estimate over measured | 1.53 |

**v4 is not better than v3 as a plain yes/no rule.** Counting BORDERLINE as "not passed", v4 agrees with the measurement in 89.7% of judgements and v3 in 91.9%. Both cover 64 of 65 cells. What v4 adds is that it says when it does not know, works above the KV limit and below half of it, and checks inter-token latency.

The percentile (0.95 to 0.99), the nearby loads and separate margins for overload were compared on these cells. All combinations covered 63 or 64 cells with 14% to 21% borderline, so the choice hardly matters. The 1300 judgements come from 65 cells and are not independent.

## Pass marks for tier F (all four)

Targets 5, 10, 20 and 50 s on 25 cells: 100 judgements. Score with `python scripts/f2_v4_score.py <sweepdir> --json-out <sweepdir>/f2_v4_score.json`, once, when the manifest is COMPLETE. The invalid-run rules are those of v3.

1. **Covered:** at least 24 of 25 measured p95 values are at or below the upper estimate.
2. **No wrong PASS:** none.
3. **Accurate when decided:** at least 95% of PASS and RISKY answers are right.
4. **Useful:** at most 30 of 100 judgements are BORDERLINE, and at least 10 are PASS.

`status` in `configs/f2_v4.json` becomes PASS, and the rule may answer PASS, only when this test and the [random-arrival test](f2_rate_prereg.md) both pass. Until then a safe change gets UNKNOWN. If one fails, `status` becomes FAIL and the rule blocks.

## What I expect

My guess: about two chances in three that it passes. The likeliest failure is coverage: two misses are enough. (2048, 576) at load 1.0 and 1.5 is the riskiest, because the closest measured shape, (1536, 576), was the worst simulated one there (measured 1.60 and 1.34 times the simulation). (384, 640) at load 1.5 sits on a cliff: 13 s simulated, more than 40 s with 5% more clients.

## Predictions for a startup KV cache of 443,536 tokens

| Prompt | Output | Load | Clients | Lower (s) | Point (s) | Upper (s) | 5 s | 10 s | 20 s | 50 s |
|---:|---:|---:|---:|---:|---:|---:|---|---|---|---|
| 2048 | 576 | 0.5 | 85 | 4.79 | 5.61 | 9.64 | BORDERLINE | PASS | PASS | PASS |
| 2048 | 576 | 0.75 | 127 | 8.79 | 10.48 | 16.87 | RISKY | BORDERLINE | PASS | PASS |
| 2048 | 576 | 1.0 | 169 | 13.71 | 15.32 | 24.95 | RISKY | RISKY | BORDERLINE | PASS |
| 2048 | 576 | 1.5 | 254 | 54.70 | 62.59 | 86.44 | RISKY | RISKY | RISKY | RISKY |
| 2048 | 576 | 2.0 | 339 | 67.76 | 75.81 | 104.34 | RISKY | RISKY | RISKY | RISKY |
| 384 | 640 | 0.5 | 217 | 2.68 | 3.97 | 5.11 | BORDERLINE | PASS | PASS | PASS |
| 384 | 640 | 0.75 | 325 | 4.30 | 4.65 | 7.74 | BORDERLINE | PASS | PASS | PASS |
| 384 | 640 | 1.0 | 433 | 6.02 | 6.96 | 10.83 | RISKY | BORDERLINE | PASS | PASS |
| 384 | 640 | 1.5 | 650 | 11.36 | 13.32 | 53.31 | RISKY | RISKY | BORDERLINE | BORDERLINE |
| 384 | 640 | 2.0 | 867 | 102.35 | 127.16 | 190.70 | RISKY | RISKY | RISKY | RISKY |
| 1024 | 448 | 0.5 | 151 | 3.92 | 5.11 | 8.98 | BORDERLINE | PASS | PASS | PASS |
| 1024 | 448 | 0.75 | 226 | 7.83 | 8.43 | 14.77 | RISKY | BORDERLINE | PASS | PASS |
| 1024 | 448 | 1.0 | 301 | 11.65 | 13.62 | 21.88 | RISKY | RISKY | BORDERLINE | PASS |
| 1024 | 448 | 1.5 | 452 | 49.96 | 64.43 | 107.71 | RISKY | RISKY | RISKY | BORDERLINE |
| 1024 | 448 | 2.0 | 603 | 85.57 | 94.68 | 125.29 | RISKY | RISKY | RISKY | RISKY |
| 1792 | 192 | 0.5 | 112 | 6.07 | 6.54 | 12.17 | RISKY | BORDERLINE | PASS | PASS |
| 1792 | 192 | 0.75 | 168 | 8.32 | 9.96 | 18.28 | RISKY | BORDERLINE | PASS | PASS |
| 1792 | 192 | 1.0 | 224 | 15.29 | 17.03 | 28.91 | RISKY | RISKY | BORDERLINE | PASS |
| 1792 | 192 | 1.5 | 335 | 37.32 | 42.87 | 63.79 | RISKY | RISKY | RISKY | BORDERLINE |
| 1792 | 192 | 2.0 | 448 | 51.60 | 58.85 | 85.05 | RISKY | RISKY | RISKY | RISKY |
| 768 | 256 | 0.5 | 217 | 3.91 | 5.56 | 8.97 | BORDERLINE | PASS | PASS | PASS |
| 768 | 256 | 0.75 | 325 | 8.28 | 9.92 | 16.13 | RISKY | BORDERLINE | PASS | PASS |
| 768 | 256 | 1.0 | 433 | 13.16 | 15.29 | 23.39 | RISKY | RISKY | BORDERLINE | PASS |
| 768 | 256 | 1.5 | 650 | 52.24 | 58.75 | 78.90 | RISKY | RISKY | RISKY | RISKY |
| 768 | 256 | 2.0 | 867 | 65.35 | 73.04 | 97.53 | RISKY | RISKY | RISKY | RISKY |

The scorer uses the KV size and the concurrency of the real run.

## Limits

- One GPU, one model, one configuration, closed loop, all clients starting together, fixed lengths.
- J7 has no loads under 0.5, but the 3 s and 5 s targets in `configs/slos.yaml` are only reachable there. A J7 pass does not prove F2 at the targets we really use. That needs its own test: [random arrivals](f2_rate_prereg.md).
