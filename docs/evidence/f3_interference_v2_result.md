# F3 interference matrix on the B200: v1 FAIL, v2 PASS

Two preregistered tests, each run and scored once on 19 December 2026. Rise and solo TTFT p95 values are MEASURED unless marked MODELED. Qwen3-32B-FP8 on vLLM 0.11.1, one B200, idle gate 936 MiB and 0% before the run.

| Test | Commit | Floods | Verdict |
|---|---|---|---|
| [v1](f3_interference_prereg.md) ([result](f3_interference_result.md)) | `6d933d73` | 100, 300 | **FAIL** (condition 2 at flood 300, ratio 0.297) |
| [v2](f3_interference_v2_prereg.md) | `409d2099` | 200, 400 | **PASS** |

v2 is a new test on new floods, not a re-score of v1. The change between them is one modeling fix: the simulator now queues requests above the server's `max_num_seqs=512`, which v1 did not model. That fix was diagnosed after seeing the v1 flood-300 data, which the v2 preregistration discloses. The v2 predictions were committed before the run.

## v2 run

Manifest `completed` at commit `409d2099`. The vLLM log and config show `max_num_seqs=512` (the v2 validity precondition). Mechanism `mech-c8d3a783e6`. The verdict JSON starts with sha256 `5df78bb52171d46eab5d`, the coalitions file with `eacec82b83097e95d3a0`. The raw archive stays on the DGX.

## The three conditions

| Condition | Flood 200 | Flood 400 |
|---|---|---|
| 1. Same top aggressor for victim AIML (measured CSE, modeled CSE) | pass | pass |
| 2. Modeled AIML rise from CSE within 0.5 to 2.0 times the measured rise | pass, ratio 0.627 | pass, ratio 0.840 |
| 3. Same top aggressor for victim OPS (measured CSE, modeled CSE) | pass | pass |

## Rise in the victim's TTFT p95 caused by each aggressor, seconds

| Flood | Victim | Aggressor | Measured | Modeled |
|---:|---|---|---:|---:|
| 200 | AIML | CSE | 5.93 | 3.72 |
| 200 | AIML | OPS | 0.67 | 1.86 |
| 200 | CSE | AIML | 5.79 | 2.45 |
| 200 | CSE | OPS | 4.17 | 2.23 |
| 200 | OPS | AIML | 1.67 | 2.54 |
| 200 | OPS | CSE | 5.25 | 4.75 |
| 400 | AIML | CSE | 18.87 | 15.84 |
| 400 | AIML | OPS | -0.38 | -0.24 |
| 400 | CSE | AIML | 2.32 | 1.26 |
| 400 | CSE | OPS | 0.40 | 0.44 |
| 400 | OPS | AIML | 1.63 | 1.02 |
| 400 | OPS | CSE | 18.54 | 15.58 |

## Solo TTFT p95, seconds

| Flood | Tenant | Measured | Modeled |
|---:|---|---:|---:|
| 200 | AIML | 2.00 | 4.11 |
| 200 | CSE | 4.37 | 5.61 |
| 200 | OPS | 0.05 | 1.02 |
| 400 | AIML | 2.16 | 4.11 |
| 400 | CSE | 18.19 | 18.84 |
| 400 | OPS | 0.05 | 1.02 |

## What this does and does not show

- **Both results stand.** v1 FAIL is not overwritten by v2 PASS. v1 found the model missing the server queue; v2 tests the fixed model on fresh floods.
- **Ranking is right, size is approximate.** The top aggressor was CSE for both victims in every checked cell. The modeled rise from CSE is 0.63 to 0.84 times the measured one, so the model under-predicts the heavy-flood harm.
- **Thin margin at flood 200.** A ratio of 0.627 is close to the 0.5 floor.
- **Known gap, unfixed.** Light-load solo TTFT is over-predicted by about 2× for AIML (4.11 modeled vs 2.00 and 2.16 measured) and by about 20× for OPS. The verdict rule does not test this.
- **Scope.** One GPU, one model, one vLLM configuration, three tenants with synthetic arrival shapes, one run per flood setting. The result does not generalize beyond that.
- **Attribution is advisory.** F3 here is the Shapley split of modeled latency rise. This test checks it against measured coalition runs; it does not make the split a causal guarantee.
