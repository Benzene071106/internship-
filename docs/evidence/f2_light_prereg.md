# F2 with fixed clients at light load: findings, candidate v4b and plan for tier I (J10)

Written before any tier I cell was run. Everything under "Findings" is **simulation or old data, not a DGX pass**. The frozen v4 rule, its margins and the J7, J8 and J9 plans are unchanged.

## Findings

`python scripts/f2_light_study.py` prints these numbers. It asks v4 about 600 random shapes at loads 0.01 to 0.485, with the clients starting together, and lets a changed simulator play the real server.

**1. v4 is safe there, but mostly no help.** At the 3 s and 5 s targets 86% of its TTFT answers are BORDERLINE and 8% are PASS. The opening burst puts the simulated TTFT p95 between 3 and 5 s in 66% of the cases.

**2. It can wrongly answer PASS in three ways:**

| The real server differs by | Wrong PASS, TTFT (92 PASS answers) | Wrong PASS, inter-token latency (393) |
|---|---:|---:|
| nothing, or every step 50% slower | 0 | 0 |
| every step 2 times slower | 7 | 46 |
| a prompt one token longer than stated | 0 | 0 |
| one token longer, and 20% slower | 1 | 0 |
| prompts 0 to 3 tokens longer, mixed, and 20% slower | 1 | 1 |

- **Prompt length.** A step whose token total is not a multiple of 4 is much slower ([measured on 18 December](../engine_sim.md), cause unknown). When all clients start together, one extra token can change p95 by a factor of 2 to 4. The measured p95 then lies above v4's upper estimate in about 1% to 3% of the cases. It is rare, but a real prompt length is never known to the token.
- **A server 2 times slower**, for example on a shared GPU. No margin should cover that. Keep the check that the GPU is ours alone.
- **One old cell.** With margins that do not know its shape, v4 passes the 3 s target for prompt 256, output 64, 32 clients (upper 2.83 s, measured 3.31 s). That GPU was shared and the cell finished about 40% fewer requests than simulated, so interference is likely but not proven. The frozen margins include this cell and answer BORDERLINE. **v4b does not explain it.**

**3. What makes 18% of the answers on the 65 confirmation cells BORDERLINE.** Mostly the simulator's own spread, and an upper margin that comes from a disturbed run. [Somebody else used the GPU in 18 of the 25 tier E cells](j5_shared_gpu.md), and all five cells that need an upper margin are among them. The 18 were picked by GPU memory, not by their latency.

| Range, margins from the other shapes | BORDERLINE, all 65 cells | Wrong PASS | BORDERLINE, 47 undisturbed cells | Wrong PASS |
|---|---:|---:|---:|---:|
| v4 | 18.3% | 0 | 12.4% | 0 |
| without the lower margin | 16.2% | 0 | 10.0% | 0 |
| without the upper margin | 12.5% | 5 | 12.4% | 0 |
| without both margins | 10.4% | 5 | 10.0% | 0 |

Without the 18 cells the upper TTFT margin would be 1.0 instead of 1.287, every cell stays covered, and all 823 decided answers are right. So v4's frozen margin is wider than a clean GPU needs. That makes it answer BORDERLINE too often, not PASS too often. **v4 stays frozen for J7.** A narrower margin is a later version and needs its own blind test: this look back was made after the values were known.

At light load the margins matter more: they come from the shared GPU of 8 December. In the simulated cases above, BORDERLINE for TTFT would fall from 86% to 48% with v4's margins for higher loads, and to 33% with margins from the undisturbed cells. Without any margin it is 32%. Only clean cells at light load can show which one is right.

## Candidate v4b

[`twinloop/f2_v4b.py`](../../twinloop/f2_v4b.py): the upper estimate is the highest over the stated prompt length and the next three. Nothing else changes, and no gate uses it. In the simulation it removes every wrong PASS from a fixed offset. One remains when lengths are mixed and the server is 20% slower. PASS answers drop from 7.7% to 6.6% for TTFT and from 32.8% to 30.8% for inter-token latency.

Tier E plays no part in v4b: the effect comes from the simulator and the step times of 18 December, and stays the same without those cells. It was built and checked with the same simulator, so only the GPU can say whether the effect exists for whole requests. The GPU was idle before and after [each run of 18 December](dgx_fairness_distinct.md), but nothing sampled its memory in between, so a short visitor cannot be ruled out: one more reason to need the alignment probe first.

## Run

Only if the [alignment probe](align_probe_prereg.md) finds that unaligned steps are slower. If it does not, v4b is dropped and this run is not needed.

Tier I: 16 cells, eight new shapes with fixed clients, each run a second time with one more prompt token. Seed 71, shuffled, server and timing of tier F. About 1 h 45 min. It is the last job and the first to drop.

`bash scripts/holiday_sweeps.sh` starts it after [J11](j11_prereg.md), and only if a result of the alignment probe says CONFIRMED or MIXED. With REFUTED or without a result it is skipped. **Merge this plan only after J9 has started:** an earlier merge moves main past J9's tag, and J9 would never start.

The [cell rule of J7 to J9](cell_rule_amendment.md) applies, and a cell that a stop cut off is measured again. If an undisturbed cell fails by itself, nothing is scored. Once, when every cell counts:

```bash
python3 -m b200.clean_cells --out ~/sweeps/cells-j10 ~/sweeps/j10-*
python3 scripts/f2_light_score.py ~/sweeps/cells-j10 --json-out ~/f2_light_score.json
```

*(Changed on 24 December 2026, before any tier I cell was run: how it is started, and judged cell by cell instead of as a whole run. Cells, estimates and pass marks are the same.)*

## Pass marks (all three)

Both cells of a pair are judged by the estimate for the shorter prompt.

1. **The effect is real:** the longer prompt is at least 1.2 times slower in at least 5 of the 7 pairs chosen for it: TTFT p95 for (704, 544) and (1088, 512), inter-token p95 for the other five. (832, 544) is a control and does not count.
2. **Covered:** at least 31 of 32 values are at or below v4b's upper estimate.
3. **v4b gives no wrong PASS.**

The score of v4 is printed next to it. If mark 1 fails, v4 stays as it is. If 2 or 3 fails, v4b is not used either, and fixed clients at light load stay "measure first". The seven shapes were picked because the simulator shows a large effect there, so they say whether it exists, not how often it happens.

This run does not test whether F2 is useful there. Its cells may set new, narrower light-load margins, but those would need their own test.

## Estimates for a startup KV cache of 443,536 tokens

| Prompt | Output | Clients | Load | TTFT p95, v4 (s) | v4b upper | 3 s | 5 s | ITL p95, v4 (ms) | v4b upper | 50 ms | 100 ms |
|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---|---|
| 704 | 544 | 26 | 0.07 | 0.64 to 3.93 | 6.57 | BORDERLINE | PASS, v4b BORDERLINE | 16 to 33 | 38 | PASS | PASS |
| 1088 | 512 | 18 | 0.06 | 0.66 to 3.87 | 6.45 | BORDERLINE | PASS, v4b BORDERLINE | 17 to 34 | 38 | PASS | PASS |
| 448 | 96 | 238 | 0.29 | 1.86 to 6.63 | 6.91 | BORDERLINE | BORDERLINE | 116 to 207 | 419 | RISKY | RISKY |
| 704 | 192 | 166 | 0.34 | 1.83 to 5.89 | 8.35 | BORDERLINE | BORDERLINE | 69 to 123 | 277 | RISKY | BORDERLINE |
| 1216 | 96 | 84 | 0.25 | 1.85 to 5.14 | 6.92 | BORDERLINE | BORDERLINE | 115 to 215 | 399 | RISKY | RISKY |
| 1280 | 544 | 76 | 0.31 | 1.93 to 5.94 | 7.71 | BORDERLINE | BORDERLINE | 34 to 64 | 108 | BORDERLINE | PASS, v4b BORDERLINE |
| 1600 | 576 | 82 | 0.40 | 2.24 to 9.10 | 11.01 | BORDERLINE | BORDERLINE | 37 to 70 | 133 | BORDERLINE | PASS, v4b BORDERLINE |
| 832 | 544 | 12 | 0.04 | 1.47 to 3.83 | 3.84 | BORDERLINE | PASS | 17 to 30 | 30 | PASS | PASS |
