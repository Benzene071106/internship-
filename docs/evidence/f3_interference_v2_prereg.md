# F3 interference matrix v2: preregistration

Written on 19 December 2026 after the [v1 result](f3_interference_result.md) (FAIL, condition 2 at flood 300) and before any v2 measurement exists. The v1 FAIL stands. v2 is a new test of a changed model, on floods that v1 did not use.

## Diagnosis from v1

At flood 300 the modeled CSE solo TTFT p95 was 6.12 s against 16.10 s measured, and the modeled AIML rise from CSE 4.48 s against 15.09 s measured. About 740 requests arrive within 2 s, more than the 512 concurrent sequences the serving engine allows (`max_num_seqs=512`, the default in `b200/full_sweep.sh`, used by the launcher). The excess must wait for a slot to free. The simulator's baseline policy had no concurrency limit, so it never modeled that wait. This is a missing physical constant, not a fitted parameter.

## The change

`interference_replay` takes `server_cap`, passed to the simulator as the policy's `global_max_inflight`. The checker sets it to 512. Nothing is fitted to the coalition data: the mechanism is the same one fitted on the historical sweep at `13158109`.

## Disclosure

The diagnosis used the v1 flood-300 measurements, and a post-hoc check showed the capped model near them (CSE solo 15.58 s, AIML rise from CSE 15.53 s, OPS rise from CSE 13.89 s against 16.10, 15.09 and 14.74 measured). That check is not scored. v2 is tested only on floods 200 and 400, which v1 never measured.

## Predictions committed before the run (MODELED, seconds)

| Flood | AIML rise from CSE | OPS rise from CSE | AIML solo | CSE solo |
|---:|---:|---:|---:|---:|
| 200 | 3.71 | 4.75 | 4.11 | 5.61 |
| 400 | 15.84 | 15.58 | 4.11 | 18.84 |

## Measurement and verdict

Same as [v1](f3_interference_prereg.md) except: floods 200 and 400 (launcher default `FLOODS='200 400'`), modeled with `server_cap=512`. All 7 coalitions, 3 repeats, 256 repeated words plus a request id, 128 output tokens, tenants AIML 60 req/s, CSE at the flood rate, OPS 10 req/s for 2 s. Targets AIML 3.0 s, CSE 5.0 s, OPS 3.0 s.

**PASS** only if, at both floods: (1) the aggressor with the largest rise on victim AIML is the same in the modeled and measured matrices; (2) the modeled rise on AIML from that aggressor is between 0.5 and 2.0 times the measured rise; (3) the same top aggressor for victim OPS in both. **FAIL** otherwise. **INVALID** if any tenant in any coalition cell has under 95% of requests served, if the run manifest is not `completed`, or if the run's server log does not show `max_num_seqs=512`. One scoring run only; no rerun after seeing the result.

## Known limitation, not addressed in v2

At light load the modeled solo TTFT is about two to three times the measured value (v1 flood 100: AIML 4.11 s modeled, 2.01 s measured). The rise-based verdict does not test solo levels, so v2 can pass while that error remains.
