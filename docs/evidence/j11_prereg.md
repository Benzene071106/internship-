# J11 (tier J): a larger blind test for F2 v4, on cells shared with F1

Written on 24 December 2026, before any tier J cell was run. Predictions are MODELED, collected values will be MEASURED. Scored once. A failure stands. The v4 rule, its margins and the simulator are frozen. F1's error band has its own plan and scorer for the same cells.

## Why, after J7 and J8

| What a PASS of F2 v4 rests on | So far | J11 |
|---|---|---|
| Random arrivals on shapes the simulator was not fitted on | nothing yet; J9 has 12 cells | 54 cells |
| Fixed clients below half of the KV capacity | no GPU test | 18 cells |
| Inter-token latency with fixed clients above that | J7 looked at TTFT only | 36 cells |
| Prompt lengths that are not a multiple of 4, where the simulator expects slower steps | nothing: J7, J8 and J9 use round lengths | 15 of 18 shapes |

## The cells

108 cells: 18 shapes with six loads each. A public seed drew them ([`scripts/j11_draw.py`](../../scripts/j11_draw.py), [`configs/j11_cells.json`](../../configs/j11_cells.json)), so nobody chose an easy or a hard one. They were pushed (commit `e027d97`) before anyone looked at a prediction for them.

- Shapes: prompt 384 to 2048 and output 64 to 640 tokens, log-uniform, any whole number. None was measured or planned before.
- **Random:** three arrival rates, one from each third between 20% and 100% of the highest simulated rate.
- **Light:** one number of fixed clients at 5% to 45% of the KV capacity.
- **Heavy:** two, at 50% to 100% and at 100% to 200%.
- A load was drawn again if the simulator finishes fewer than 300 requests there (150 for random arrivals), because such a cell would be refused for too few samples.

Server, warm-up and window are those of J7 to J9.

## Run

`bash scripts/holiday_sweeps.sh`, called again while it returns 3. About 10.5 GPU hours in rounds of at most 30 cells, over several nights if needed. The [cell rule of J7 to J9](cell_rule_amendment.md) applies from the start, with two additions, both fixed before the run:

1. A cell that a stop, a kill or a reboot cut off has no result and is measured again.
2. **A cell that failed by itself, or took our server down, is never measured again and counts as infinitely slow.** The sweep goes on with the others. So a load that breaks the server cannot be repeated until it looks good.

When every cell is settled, once:

```bash
python3 -m b200.clean_cells --out ~/sweeps/cells-j11 ~/sweeps/j11-*
python3 scripts/j11_f2_score.py ~/sweeps/cells-j11 --json-out ~/j11_f2_score.json
```

## Pass marks: three separate verdicts

| | Random, 54 cells | Light, 18 cells | Heavy, 36 cells |
|---|---:|---:|---:|
| TTFT targets (s) | 3, 5 | 3, 5 | 5, 10, 20, 50 |
| Inter-token targets (ms) | 50, 100 | 50, 100 | 100, 200, 400, 800 |
| Values at or below the upper estimate, at least | 103 of 108 | 35 of 36 | 69 of 72 |
| Wrong PASS | 0 | 0 | 0 |
| Right when it says PASS or RISKY, at least | 95% | 95% | 95% |
| BORDERLINE, at most | 86 of 216 | no mark | 115 of 288 |
| PASS answers, at least | 20 | 8 | 20 |

Light load has no mark for BORDERLINE, because [v4 is known to answer that most of the time there](f2_light_prereg.md). A pass says that its few PASS answers can be trusted, not that it is useful there.

**What each verdict decides**

- **Random** fails: v4 may not answer PASS for shapes the simulator was not fitted on, whatever J9 says.
- **Light** passes: v4 may also answer PASS for fixed clients below half of the capacity. Fails: they keep getting UNKNOWN.
- **Heavy** passes: v4 may also answer PASS for inter-token latency with fixed clients above that. Fails: it stays UNKNOWN.

## How strict this is

If the real server differs from the simulator by a random factor per value (standard deviation in the first column), the plan passes this often, in 200 simulated tests each:

| Spread | Random | Light | Heavy |
|---:|---:|---:|---:|
| 10% | 100% | 98% | 100% |
| 20% | 100% | 76% | 99% |
| 30% | 96% | 42% | 50% |

If the server were exactly like the simulator, the answers would be 56 PASS, 36 BORDERLINE and 124 RISKY (random), 8, 47 and 17 (light), 85, 71 and 132 (heavy). Many RISKY answers are easy: two thirds of the random cells are close to or beyond what the server can take. The hard part of the test is coverage and the PASS answers. The judgements of one cell are not independent.

## Limits

One model, one server setting, one GPU, probably beside another tenant's idle memory. Every request of a cell has the same length. Real traffic is a mix, and nothing here tests that.

## Estimates for a startup KV cache of 443,536 tokens

P is PASS, B is BORDERLINE, R is RISKY, for the targets of the group from left to right. Share is the share of the highest rate, or of the KV capacity for fixed clients.

| Group | Prompt | Output | Requests/s or clients | Share | TTFT p95 (s) | Answers | ITL p95 (ms) | Answers |
|---|---:|---:|---:|---:|---:|---|---:|---|
| random | 419 | 147 | 7.07 | 0.35 | 0.13 to 0.49 | P P | 21 to 44 | P P |
| random | 419 | 147 | 12.19 | 0.60 | 27.87 to 108.34 | R R | 619 to 1229 | R R |
| random | 419 | 147 | 20.34 | 1.00 | 44.75 to 172.37 | R R | 425 to 866 | R R |
| random | 425 | 80 | 5.65 | 0.23 | 0.12 to 0.33 | P P | 19 to 36 | P P |
| random | 425 | 80 | 12.66 | 0.52 | 0.39 to 30.92 | B B | 116 to 1666 | R R |
| random | 425 | 80 | 19.77 | 0.81 | 7.01 to 79.16 | R R | 630 to 1417 | R R |
| random | 471 | 613 | 1.73 | 0.20 | 0.06 to 0.31 | P P | 15 to 28 | P P |
| random | 471 | 613 | 5.6 | 0.66 | 52.71 to 183.32 | R R | 278 to 559 | R R |
| random | 471 | 613 | 7.88 | 0.93 | 150.17 to 516.50 | R R | 349 to 697 | R R |
| random | 490 | 143 | 4.22 | 0.24 | 0.13 to 0.37 | P P | 17 to 33 | P P |
| random | 490 | 143 | 9.24 | 0.53 | 0.59 to 81.49 | B B | 177 to 1245 | R R |
| random | 490 | 143 | 15.93 | 0.92 | 35.61 to 135.56 | R R | 433 to 913 | R R |
| random | 515 | 69 | 8.08 | 0.38 | 0.29 to 0.99 | P P | 53 to 143 | R B |
| random | 515 | 69 | 13.17 | 0.61 | 2.31 to 32.28 | B B | 856 to 1710 | R R |
| random | 515 | 69 | 21.04 | 0.98 | 21.73 to 174.27 | R R | 587 to 1452 | R R |
| random | 534 | 427 | 2.78 | 0.28 | 0.15 to 0.49 | P P | 19 to 39 | P P |
| random | 534 | 427 | 5.42 | 0.54 | 0.37 to 90.28 | B B | 70 to 598 | R B |
| random | 534 | 427 | 9.39 | 0.93 | 139.80 to 373.66 | R R | 381 to 738 | R R |
| random | 570 | 82 | 7.11 | 0.36 | 0.29 to 1.01 | P P | 46 to 150 | B B |
| random | 570 | 82 | 11.92 | 0.60 | 5.29 to 53.47 | R R | 772 to 1524 | R R |
| random | 570 | 82 | 18.72 | 0.94 | 16.52 to 110.21 | R R | 522 to 1087 | R R |
| random | 593 | 512 | 2.04 | 0.21 | 0.15 to 0.51 | P P | 18 to 36 | P P |
| random | 593 | 512 | 6.86 | 0.71 | 105.81 to 283.42 | R R | 310 to 654 | R R |
| random | 593 | 512 | 7.94 | 0.82 | 118.38 to 418.68 | R R | 345 to 668 | R R |
| random | 606 | 540 | 3.83 | 0.47 | 0.27 to 0.95 | P P | 33 to 97 | B P |
| random | 606 | 540 | 5.0 | 0.61 | 23.26 to 135.88 | R R | 247 to 540 | R R |
| random | 606 | 540 | 7.6 | 0.93 | 119.92 to 416.30 | R R | 334 to 664 | R R |
| random | 624 | 389 | 4.21 | 0.44 | 0.28 to 0.91 | P P | 31 to 80 | B P |
| random | 624 | 389 | 5.31 | 0.56 | 0.44 to 95.36 | B B | 83 to 642 | R B |
| random | 624 | 389 | 7.7 | 0.81 | 80.86 to 313.97 | R R | 349 to 702 | R R |
| random | 711 | 113 | 6.1 | 0.40 | 0.37 to 1.80 | P P | 50 to 195 | B B |
| random | 711 | 113 | 9.47 | 0.62 | 10.20 to 99.75 | R R | 609 to 1281 | R R |
| random | 711 | 113 | 14.32 | 0.93 | 27.16 to 127.95 | R R | 436 to 910 | R R |
| random | 853 | 271 | 3.28 | 0.38 | 0.30 to 1.09 | P P | 27 to 70 | B P |
| random | 853 | 271 | 5.83 | 0.67 | 26.71 to 131.05 | R R | 359 to 725 | R R |
| random | 853 | 271 | 6.57 | 0.75 | 40.76 to 155.03 | R R | 335 to 711 | R R |
| random | 913 | 67 | 4.7 | 0.38 | 0.42 to 1.64 | P P | 53 to 152 | R B |
| random | 913 | 67 | 7.52 | 0.61 | 1.43 to 46.93 | B B | 499 to 1773 | R R |
| random | 913 | 67 | 10.19 | 0.83 | 12.72 to 150.50 | R R | 723 to 1675 | R R |
| random | 931 | 551 | 1.96 | 0.30 | 0.26 to 0.86 | P P | 21 to 44 | P P |
| random | 931 | 551 | 4.1 | 0.63 | 33.18 to 193.89 | R R | 238 to 459 | R R |
| random | 931 | 551 | 6.12 | 0.94 | 108.57 to 314.06 | R R | 253 to 477 | R R |
| random | 1128 | 628 | 1.44 | 0.30 | 0.27 to 0.99 | P P | 20 to 40 | P P |
| random | 1128 | 628 | 2.59 | 0.55 | 0.47 to 2.01 | P P | 36 to 138 | B B |
| random | 1128 | 628 | 3.58 | 0.76 | 34.99 to 182.05 | R R | 210 to 386 | R R |
| random | 1256 | 130 | 3.8 | 0.44 | 0.69 to 3.76 | B P | 61 to 221 | R B |
| random | 1256 | 130 | 4.87 | 0.56 | 1.67 to 63.06 | B B | 426 to 1087 | R R |
| random | 1256 | 130 | 7.22 | 0.83 | 24.25 to 159.71 | R R | 453 to 976 | R R |
| random | 1651 | 124 | 3.19 | 0.46 | 1.04 to 3.73 | B P | 71 to 323 | R B |
| random | 1651 | 124 | 4.08 | 0.59 | 1.50 to 84.45 | B B | 213 to 1162 | R R |
| random | 1651 | 124 | 6.4 | 0.93 | 23.94 to 230.42 | R R | 395 to 926 | R R |
| random | 1962 | 198 | 1.5 | 0.28 | 0.49 to 1.75 | P P | 26 to 66 | B P |
| random | 1962 | 198 | 3.05 | 0.57 | 1.63 to 27.56 | B B | 145 to 682 | R R |
| random | 1962 | 198 | 5.06 | 0.95 | 26.46 to 156.71 | R R | 262 to 600 | R R |
| light | 419 | 147 | 94 | 0.12 | 2.05 to 6.83 | B B | 42 to 124 | B B |
| light | 425 | 80 | 121 | 0.14 | 1.81 to 6.96 | B B | 65 to 250 | R B |
| light | 471 | 613 | 86 | 0.21 | 2.96 to 6.91 | B B | 30 to 56 | B P |
| light | 490 | 143 | 78 | 0.11 | 2.87 to 6.71 | B B | 62 to 121 | R B |
| light | 515 | 69 | 83 | 0.11 | 2.84 to 6.62 | B B | 128 to 234 | R R |
| light | 534 | 427 | 68 | 0.15 | 0.75 to 6.86 | B B | 22 to 55 | B P |
| light | 570 | 82 | 304 | 0.45 | 1.94 to 12.41 | B B | 190 to 586 | R R |
| light | 593 | 512 | 139 | 0.35 | 2.94 to 6.89 | B B | 54 to 97 | R P |
| light | 606 | 540 | 44 | 0.11 | 1.73 to 6.69 | B B | 21 to 41 | P P |
| light | 624 | 389 | 48 | 0.11 | 1.78 to 6.89 | B B | 23 to 46 | P P |
| light | 711 | 113 | 183 | 0.34 | 3.01 to 9.96 | R B | 258 to 496 | R R |
| light | 853 | 271 | 133 | 0.34 | 2.10 to 8.39 | B B | 55 to 194 | R B |
| light | 913 | 67 | 189 | 0.42 | 2.28 to 12.49 | B B | 256 to 748 | R R |
| light | 931 | 551 | 77 | 0.26 | 2.80 to 6.54 | B B | 43 to 81 | B P |
| light | 1128 | 628 | 109 | 0.43 | 2.88 to 9.87 | B B | 41 to 117 | B B |
| light | 1256 | 130 | 85 | 0.27 | 2.85 to 6.71 | B B | 180 to 351 | R R |
| light | 1651 | 124 | 43 | 0.17 | 2.46 to 5.75 | B B | 132 to 247 | R R |
| light | 1962 | 198 | 40 | 0.20 | 2.16 to 6.80 | B B | 46 to 178 | B B |
| heavy | 419 | 147 | 612 | 0.78 | 9.70 to 17.55 | R B P P | 371 to 840 | R R B B |
| heavy | 419 | 147 | 1152 | 1.47 | 37.16 to 70.41 | R R R B | 426 to 787 | R R R P |
| heavy | 425 | 80 | 746 | 0.85 | 9.69 to 22.68 | R B B P | 397 to 1367 | R R B B |
| heavy | 425 | 80 | 1288 | 1.47 | 25.79 to 56.25 | R R R B | 531 to 910 | R R R B |
| heavy | 471 | 613 | 294 | 0.72 | 4.31 to 8.35 | B P P P | 65 to 119 | B P P P |
| heavy | 471 | 613 | 503 | 1.23 | 9.69 to 17.54 | R B P P | 113 to 304 | R B P P |
| heavy | 490 | 143 | 473 | 0.68 | 6.46 to 14.09 | R B P P | 233 to 457 | R R B P |
| heavy | 490 | 143 | 841 | 1.20 | 17.46 to 37.85 | R R B P | 390 to 746 | R R B P |
| heavy | 515 | 69 | 459 | 0.60 | 8.32 to 16.20 | R B P P | 838 to 1604 | R R R R |
| heavy | 515 | 69 | 1470 | 1.94 | 43.79 to 76.04 | R R R B | 595 to 1014 | R R R B |
| heavy | 534 | 427 | 444 | 0.96 | 8.79 to 16.21 | R B P P | 120 to 258 | R B P P |
| heavy | 534 | 427 | 579 | 1.25 | 14.26 to 32.55 | R R B P | 219 to 456 | R R B P |
| heavy | 570 | 82 | 342 | 0.50 | 4.37 to 10.90 | B B P P | 341 to 661 | R R B P |
| heavy | 570 | 82 | 946 | 1.39 | 24.55 to 52.72 | R R R B | 521 to 887 | R R R B |
| heavy | 593 | 512 | 292 | 0.73 | 5.65 to 10.91 | R B P P | 71 to 172 | B P P P |
| heavy | 593 | 512 | 433 | 1.08 | 10.23 to 18.32 | R R P P | 105 to 230 | R B P P |
| heavy | 606 | 540 | 355 | 0.92 | 7.87 to 14.17 | R B P P | 83 to 232 | B B P P |
| heavy | 606 | 540 | 626 | 1.62 | 60.76 to 135.53 | R R R R | 276 to 570 | R R B P |
| heavy | 624 | 389 | 376 | 0.86 | 8.28 to 15.45 | R B P P | 122 to 254 | R B P P |
| heavy | 624 | 389 | 816 | 1.86 | 99.61 to 150.60 | R R R R | 329 to 613 | R R B P |
| heavy | 711 | 113 | 396 | 0.74 | 8.81 to 17.62 | R B P P | 287 to 1073 | R R B B |
| heavy | 711 | 113 | 828 | 1.54 | 37.61 to 64.15 | R R R B | 409 to 709 | R R R P |
| heavy | 853 | 271 | 289 | 0.73 | 7.90 to 16.24 | R B P P | 111 to 306 | R B P P |
| heavy | 853 | 271 | 677 | 1.72 | 60.09 to 89.95 | R R R R | 267 to 509 | R R B P |
| heavy | 913 | 67 | 446 | 0.98 | 16.42 to 29.82 | R R B P | 661 to 1925 | R R R B |
| heavy | 913 | 67 | 793 | 1.75 | 38.64 to 67.36 | R R R B | 703 to 1195 | R R R B |
| heavy | 931 | 551 | 230 | 0.77 | 7.01 to 13.55 | R B P P | 73 to 134 | B P P P |
| heavy | 931 | 551 | 341 | 1.14 | 12.74 to 24.27 | R R B P | 105 to 240 | R B P P |
| heavy | 1128 | 628 | 181 | 0.72 | 7.38 to 12.78 | R B P P | 61 to 178 | B P P P |
| heavy | 1128 | 628 | 346 | 1.37 | 21.44 to 78.72 | R R R B | 140 to 333 | R B P P |
| heavy | 1256 | 130 | 290 | 0.91 | 12.16 to 24.93 | R R B P | 274 to 706 | R R B P |
| heavy | 1256 | 130 | 481 | 1.50 | 34.54 to 59.97 | R R R B | 336 to 572 | R R B P |
| heavy | 1651 | 124 | 150 | 0.60 | 6.22 to 15.01 | R B P P | 226 to 462 | R R B P |
| heavy | 1651 | 124 | 265 | 1.06 | 16.50 to 32.40 | R R B P | 318 to 576 | R R B P |
| heavy | 1962 | 198 | 187 | 0.91 | 14.94 to 25.99 | R R B P | 195 to 659 | R B B P |
| heavy | 1962 | 198 | 284 | 1.38 | 25.26 to 58.77 | R R R B | 231 to 393 | R R P P |
