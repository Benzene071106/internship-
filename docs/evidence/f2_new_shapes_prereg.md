# F2 v4 on new shapes with random arrivals: plan for tier H (J9)

Written before any tier H cell was run. Predictions are MODELED, collected values will be MEASURED. Scored once. A failure stands. The v4 rule and its margins are frozen.

## What J7 and J8 leave open

| | Load below half of capacity | Targets of 3 s, 5 s, 50 ms, 100 ms | Shapes the simulator was not fitted on |
|---|---|---|---|
| J7 | no | no | yes |
| J8, 20 open cells | yes | yes | **no**: its four shapes are in the sweep that helped to fit the simulator |
| J9, this plan | yes | yes | yes |

The ten sealed J8 cells are new shapes too, but they are reserved for a later model and stay closed.

**Not covered by any plan:** a fixed number of clients that all start together at light load. v4 mostly answers BORDERLINE there, so give a rate instead.

## Run

12 cells: three new shapes at 0.3, 0.5, 0.7 and 0.9 of their highest simulated closed-loop rate, seed 67, shuffled, with the server and the timing of tier G. About 1 h 10 min. It runs after J8, when this plan is on main and the tag `j9-approved` is on that commit:

```bash
git clone -q https://github.com/Benzene071106/internship- ~/j9-run && cd ~/j9-run
JOB=j9 TIER=H nohup setsid bash scripts/queue_open_loop.sh "$(ls -d ~/sweeps/j8-*)" > ~/j9_queue.log 2>&1 < /dev/null &
```

*(Changed on 25 December 2026, before any tier H cell was run: if this queue has not started J9 when main moves on, it refuses to start, and `scripts/holiday_sweeps.sh --j9` measures the same 12 cells later, approved by the tag `holiday-approved`. They are judged [cell by cell](cell_rule_amendment.md). Cells, predictions and pass marks are the same.)*

When its manifest is COMPLETE, once:

```bash
cd ~/j9-run && python3 scripts/f2_rate_score.py "$(ls -d ~/sweeps/j9-*)" --json-out ~/f2_new_shapes_score.json
```

The launcher waits for J8's data and an idle GPU. If other jobs must go first, set the tag only after they are done. The run is INVALID under the rules of tier G.

**Changed on 23 December 2026 at 22:50 IST, before any tier H cell was run:** J9 is judged [cell by cell](cell_rule_amendment.md), like J7 and J8. `scripts/j9_after_fill.sh` starts it and then measures its disturbed cells again. Score the folder that `b200.clean_cells --out ~/sweeps/cells-j9 ~/sweeps/*j9-*` builds, once.

## Pass marks (all four)

24 values, 48 judgements:

1. **Covered:** at least 23 of 24 values are at or below the upper estimate.
2. **No wrong PASS.**
3. **Accurate when decided:** at least 95% of PASS and RISKY answers are right.
4. **Useful:** at most 19 of 48 answers are BORDERLINE.

If it fails, F2 v4 is not used for shapes the simulator was not fitted on, whatever J8 says.

## What could go wrong

The simulator says that random arrivals can choke this server at about 60% of its closed-loop maximum: long queues make slow steps, and slow steps make longer queues. The cells at 0.7 and 0.9 test that. If the real server copes better, RISKY answers are wrong and the test fails.

## Estimates for a startup KV cache of 443,536 tokens

| Prompt | Output | Requests/s | TTFT p95 (s) | 3 s | 5 s | ITL p95 (ms) | 50 ms | 100 ms |
|---:|---:|---:|---:|---|---|---:|---|---|
| 704 | 96 | 4.39 | 0.25 to 0.88 | PASS | PASS | 30 to 69 | BORDERLINE | PASS |
| 704 | 96 | 7.31 | 0.54 to 17.68 | BORDERLINE | BORDERLINE | 93 to 1375 | RISKY | BORDERLINE |
| 704 | 96 | 10.23 | 14.28 to 102.27 | RISKY | RISKY | 684 to 1339 | RISKY | RISKY |
| 704 | 96 | 13.16 | 13.46 to 98.04 | RISKY | RISKY | 547 to 1110 | RISKY | RISKY |
| 1088 | 576 | 1.4 | 0.27 to 0.99 | PASS | PASS | 19 to 40 | PASS | PASS |
| 1088 | 576 | 2.33 | 0.38 to 1.21 | PASS | PASS | 29 to 62 | BORDERLINE | PASS |
| 1088 | 576 | 3.25 | 0.74 to 116.20 | BORDERLINE | BORDERLINE | 82 to 431 | RISKY | BORDERLINE |
| 1088 | 576 | 4.19 | 58.86 to 198.97 | RISKY | RISKY | 222 to 430 | RISKY | RISKY |
| 1920 | 128 | 1.59 | 0.54 to 3.01 | BORDERLINE | PASS | 30 to 77 | BORDERLINE | PASS |
| 1920 | 128 | 2.65 | 0.89 to 4.23 | BORDERLINE | PASS | 71 to 348 | RISKY | BORDERLINE |
| 1920 | 128 | 3.7 | 1.83 to 60.80 | BORDERLINE | BORDERLINE | 381 to 903 | RISKY | RISKY |
| 1920 | 128 | 4.76 | 12.04 to 119.06 | RISKY | RISKY | 422 to 884 | RISKY | RISKY |

## Limits

12 cells, three shapes, one GPU, one model, fixed lengths, one kind of request at a time.
