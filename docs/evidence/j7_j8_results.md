# J7 and J8 on the DGX: results

Scored once, on 24 December 2026 at 10:54 IST, with commit `2c2f006` (F2 v3 with its own frozen tag `j7-approved`). Nothing was changed after a value was read. MODELED predictions against MEASURED latencies, Qwen3-32B-FP8 on one B200.

| Test | J7: 25 cells, new shapes, fixed clients | J8: 20 open cells, random arrivals |
|---|---|---|
| [F2 v4](f2_v4_prereg.md), [by rate](f2_rate_prereg.md) | **PASS.** Covered 25 of 25. Decided 81 of 100, all right. No wrong PASS | **PASS.** Covered 40 of 40. Decided 60 of 80, 98.3% right. No wrong PASS |
| [Engine simulator](engine_sim_prereg.md), median TTFT p95 error | **PASS.** 4.2%, limit 10% | **PASS.** 12.5%, limit 20% |
| [F1 v2](f1_sim_prereg.md), cells inside the error band | **PASS.** 21 of 25, needs 21 | **PASS.** 16 of 20, needs 16 |
| [F2 v3](f2_v3_prereg.md) | **FAIL.** Covered 25 of 25 and missed no breach, but not sharp: the median upper bound is 1.74 times the measured value | not tested |
| [F1 v1 under random arrivals](open_loop_prereg.md) | not tested | **FAIL.** 164% median error, limit 30% |

## What limits these results

- **The run rule was changed.** Under the first rule both runs were INVALID, because someone else used the GPU in 1 cell of J7 and 12 cells of J8. They were measured again, and the tests were judged [cell by cell](cell_rule_amendment.md). That rule was written after the runs had started and before any latency was read.
- **Not a GPU of our own.** Every cell was measured beside about 15 GB held by another tenant. Someone who computes without changing the memory [would not be noticed](shared_gpu_amendment.md).
- **Both F1 v2 passes are exactly at the limit.** One more miss in either test would have failed it.
- **J8's four shapes had helped to fit the simulator.** Its random arrivals were new. [J9](f2_new_shapes_prereg.md) tests new shapes and random arrivals together.
- F2 v4 left 19 of 100 and 20 of 80 judgements open, as BORDERLINE.
- One model, one server setting. The ten sealed cells of J8 stay closed.

## What follows

The plan of F2 v4 says that it may answer PASS once both tests pass, so `status` in `configs/f2_v4.json` is now `PASS`. If J9 fails, it is not used for shapes the simulator was not fitted on.

The per-cell score files are still on the DGX, in the home folder (`f2_v4_score.json`, `engine_sim_j7.json` and six more), and not yet in this repository.
