# F2 v5: plan for J12 (tier K) and a second reading of J11

Written on 26 December 2026, before any cell of J11 or J12 was run. Predictions are MODELED, collected values will be MEASURED. Scored once. A failure stands. v4 stays the rule in use until v5 has passed both parts. No gate uses v5 before that.

## The question

v4 passed J7, J8 and J9 without a wrong PASS, but left 34 of 128 judgements of J8 and J9 open. Can it decide more?

- 11 of the 34 are open because of v4's upper margins. They add 77% (TTFT) and 66% (inter-token) to the simulated upper end, and come from a sweep of 8 December that shared the GPU. Fixed clients got 29% from tier E, which was disturbed too.
- The other 23 are open because the simulator itself gives a range around the target: near the limit, the luck of the arrivals decides. No margin removes that.

## What v5 changes

One number: the upper margin is **10%** for random arrivals, and for TTFT of fixed clients at half of the KV capacity or more ([`twinloop/f2_v5.py`](../../twinloop/f2_v5.py)). Lower estimates, inter-token latency of fixed clients, and light load with fixed clients stay as in v4.

Seen data, so **not a proof**: without any margin, 62 of the 64 values of J8 and J9 and all 25 of J7 were at or below the simulated upper end. The other two were 0.1% and 0.5% above it. The 10% covers what the alignment probe measured: unaligned prompts were up to 9% slower than simulated. On J8 and J9, v5 decides 104 of 128 instead of 94, with the same single wrong RISKY and no wrong PASS.

## Why this can still fail

J8 and J9 each used one draw of random arrivals. In the simulator, other draws are harder, and the answer depends on how fast the real server is. With the real arrival times of J8 and J9, it behaved like the simulator with step times of about 0.92 to 0.98. Expected number of wrong PASS answers in J12, from 40 simulated tests each, with 8% random error per value:

| Real step times, share of the simulator's | v4, of 45 PASS | v5, of 69 PASS | v5 passes J12 |
|---:|---:|---:|---:|
| 0.92 | 0.03 | 0.05 | 98% |
| 0.96 | 0.05 | 0.12 | 92% |
| 1.00 | 0.17 | 0.50 | 62% |
| 1.04 | 0.78 | 2.02 | 10% |

So v5 is as safe as v4 only if the server is as fast as it was then. The test is made to find out. Over ordinary loads the gain is small: about 87% decided instead of 83% on the 54 random cells of J11.

## J12: 24 cells

24 new shapes with random arrivals, one rate each, and **a different draw of arrivals for every cell**. A public seed drew them ([`scripts/j12_draw.py`](../../scripts/j12_draw.py), [`configs/j12_cells.json`](../../configs/j12_cells.json)). A draw was kept only if v5 says PASS to a target of 3 s, 5 s, 50 ms or 100 ms where v4 says BORDERLINE. So every cell asks exactly what v5 adds, and these are the hardest cells for it.

About 2 h 50 min. Run by `bash scripts/holiday_sweeps.sh --j12`, called again while it returns 3, with the server, warm-up, window and [cell rules of J11](j11_prereg.md): a cell cut off by a stop is measured again, a cell that fails by itself is not and counts as infinitely slow.

**Pass marks (all three):** at least 46 of 48 values at or below v5's upper estimate; no wrong PASS; at least 20 answers that v4 leaves open.

## J11, read a second time

The same v5 estimates on J11, which was planned for v4 and has no result yet. J11's own verdicts for v4 do not change.

**Pass marks:** random arrivals: at least 103 of 108 values covered and no wrong PASS. Fixed clients under heavy load, TTFT only: at least 35 of 36 covered and no wrong PASS.

## What follows

- **Both pass:** v5 may replace v4.
- **One fails:** v4 stays, and its open answers mean "measure first". No smaller margin is tried again on the same data.
- **J11 is not complete:** v5 stays a candidate, whatever J12 says.

## Commands, once each

```bash
python3 -m b200.clean_cells --out ~/sweeps/cells-j12 ~/sweeps/j12-*
python3 scripts/f2_v5_score.py K ~/sweeps/cells-j12 --json-out ~/f2_v5_j12_score.json
python3 scripts/f2_v5_score.py J ~/sweeps/cells-j11 --json-out ~/f2_v5_j11_score.json
```

## J12: estimates of v5 for a startup KV cache of 443,536 tokens

Bold: v4 says BORDERLINE.

| Prompt, output, requests/s | TTFT p95 (s) | 3 s | 5 s | ITL p95 (ms) | 50 ms | 100 ms |
|---|---:|---|---|---:|---|---|
| p1051_o136-rate2.14 | 0.27 to 0.59 | PASS | PASS | 23 to 34 | **PASS** | PASS |
| p1096_o68-rate4.61 | 0.58 to 1.94 | **PASS** | PASS | 66 to 225 | RISKY | BORDERLINE |
| p1163_o143-rate2.22 | 0.35 to 0.66 | PASS | PASS | 25 to 44 | **PASS** | PASS |
| p1182_o145-rate4.43 | 0.81 to 2.85 | **PASS** | PASS | 91 to 571 | RISKY | BORDERLINE |
| p1260_o175-rate3.47 | 0.59 to 2.36 | **PASS** | PASS | 49 to 118 | BORDERLINE | BORDERLINE |
| p1436_o129-rate2.29 | 0.44 to 1.04 | PASS | PASS | 30 to 48 | **PASS** | PASS |
| p1519_o124-rate3.75 | 1.15 to 2.87 | **PASS** | PASS | 119 to 633 | RISKY | RISKY |
| p1689_o67-rate1.89 | 0.49 to 1.41 | PASS | PASS | 39 to 67 | BORDERLINE | **PASS** |
| p1770_o83-rate2.43 | 0.66 to 2.22 | **PASS** | PASS | 44 to 123 | BORDERLINE | BORDERLINE |
| p1797_o86-rate3.07 | 1.00 to 2.73 | **PASS** | PASS | 97 to 262 | RISKY | BORDERLINE |
| p1823_o489-rate2.04 | 0.70 to 2.51 | **PASS** | PASS | 37 to 112 | BORDERLINE | BORDERLINE |
| p1887_o101-rate2.89 | 0.97 to 2.71 | **PASS** | PASS | 89 to 273 | RISKY | BORDERLINE |
| p1896_o275-rate1.93 | 0.62 to 2.11 | **PASS** | PASS | 35 to 59 | BORDERLINE | PASS |
| p2010_o139-rate2.15 | 0.72 to 2.79 | **PASS** | PASS | 44 to 126 | BORDERLINE | BORDERLINE |
| p2027_o362-rate1.94 | 0.76 to 2.74 | **PASS** | PASS | 40 to 111 | BORDERLINE | BORDERLINE |
| p428_o153-rate7.69 | 0.15 to 0.36 | PASS | PASS | 24 to 36 | **PASS** | PASS |
| p439_o548-rate4.55 | 0.15 to 0.53 | PASS | PASS | 25 to 86 | BORDERLINE | **PASS** |
| p472_o64-rate12.39 | 0.58 to 3.26 | BORDERLINE | **PASS** | 199 to 1109 | RISKY | RISKY |
| p537_o127-rate5.6 | 0.21 to 0.41 | PASS | PASS | 31 to 46 | **PASS** | PASS |
| p590_o132-rate5.03 | 0.22 to 0.47 | PASS | PASS | 29 to 47 | **PASS** | PASS |
| p773_o176-rate3.7 | 0.26 to 0.55 | PASS | PASS | 27 to 44 | **PASS** | PASS |
| p775_o383-rate2.93 | 0.25 to 0.54 | PASS | PASS | 24 to 37 | **PASS** | PASS |
| p788_o568-rate2.57 | 0.23 to 0.57 | PASS | PASS | 24 to 35 | **PASS** | PASS |
| p855_o461-rate3.21 | 0.35 to 0.72 | PASS | PASS | 33 to 67 | BORDERLINE | **PASS** |
