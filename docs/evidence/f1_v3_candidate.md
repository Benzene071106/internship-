# F1 v3 candidate: why random arrivals failed on J11, and a repair

Written on 28 December 2026. F1 v2 stays frozen and its J11 verdict stays **FAIL**. No GPU time was used here. This part was written and pushed before J11's single cells were read.

**What was known when the candidate was made:** J11's summary (74 of 90 inside, random arrivals 41 of 54, every miss below the band, median error 20.1% random and 2.1% fixed clients). So the check below is on held-out cells, but it is not blind.

## Choices, made on J8 and J9 only (32 cells with random arrivals, seen before)

1. **Step cost.** v2 charges the context of generating requests in full in every step that reads a prompt. That cost was fitted on steps that read thousands of tokens. v3 charges it in proportion to the prompt tokens read, up to 1,024.
2. **Band.** For random arrivals, v3's band also covers a server that is 5% faster.

| J8 and J9 | F1 v2 | v3 |
|---|---:|---:|
| Inside the band | 27 of 32 | 32 of 32 |
| Median error J8, J9 | 12.5%, 10.3% | 7.7%, 10.2% |
| Middle value of upper over lower end | 2.7 | 3.0 |

## Check on J11, once

The marks are those of [J11's plan](f1_holiday_prereg.md): band at least 79 of 90, 44 of 54 random and 29 of 36 fixed; median error at most 20% random and 10% fixed.

The choices above were pushed as commit `4802105`. Then the cells were read and checked, one time:

| J11 | Needed | F1 v2, the scored verdict | v3 candidate, held-out |
|---|---:|---:|---:|
| All cells inside | 79 of 90 | 74, FAIL | 89 |
| Random arrivals inside | 44 of 54 | 41, FAIL | 54 |
| Fixed clients inside | 29 of 36 | 33 | 35 |
| Median error, random arrivals | at most 20% | 20.1%, FAIL | 12.8% |
| Median error, fixed clients | at most 10% | 2.1% | 1.8% |

**This is not a PASS for F1.** v3 meets the marks on cells whose summary was known when it was made. It needs new cells for a verdict.

What each change does on the 54 cells with random arrivals:

| | Inside | Median error | Middle value of upper over lower end | Bands wider than 4 times |
|---|---:|---:|---:|---:|
| v2 | 41 | 20.1% | 2.7 | 19 |
| step cost only | 49 | 12.8% | 2.8 | 19 |
| faster server in the band only | 49 | 20.1% | 3.1 | 21 |
| both, v3 | 54 | 12.8% | 3.5 | 24 |

The first change is a real gain: more cells inside, with almost the same width. The second one is partly paid for with a wider band.

## The cause

With random arrivals, most steps read one short prompt beside many generating requests. v2 made these steps too slow. With a fixed number of clients, prompts are mostly read in large steps, where v2's cost was right. That is why the same simulator had an error of 2% there.

A small error per step grows near overload. The simulated server falls behind, fills its KV cache and builds a queue that the real one did not have:

| Prompt, output, requests/s | Measured TTFT p95 | v2 | v3 |
|---|---:|---:|---:|
| 606, 540, 5.0 | 0.79 s | 72.0 s | 1.02 s |
| 624, 389, 5.31 | 0.65 s | 14.0 s | 0.77 s |
| 471, 613, 5.6 | 1.36 s | 101.6 s | 53.9 s |

All 13 misses of v2 lie below its band, as this cause predicts. [Likely, not proven: the time of a single step was not measured, only the latency of requests.]

## What is still wrong

- v3 is still too slow at the edge of overload. In 6 of the 54 cells its simulated p95 is more than twice the measured one; v2 has 8. There, use the band and not the point.
- 54 of 54 inside may mean that the band is now wider than it needs to be.
- J8, J9 and J11 use one model on one server setting. The second model has its own constants, and v3 was not tried on it.

## Next

A blind test of v3 on new shapes, with marks written first. No GPU test before 30 December, 08:00 IST. Until then the product keeps v2.

    python -m twin.f1_sim3 --check docs/evidence/f1_j11_cells.csv     # repeats the check, no GPU
