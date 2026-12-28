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
