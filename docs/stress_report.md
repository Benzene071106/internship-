# CPU stress report

Run from the repository root with `python -m stress.run_all --quick` or
`python -m stress.run_all --full`. Both profiles use synthetic data and
loopback. Install the optional `stress` extra for the Hypothesis checks.
For each reproduction below run
`python -m pytest --runxfail -q tests/stress_regressions/<node>`.

| ID | Component | Severity | Reproduction node | Expected | Actual | Suspected location |
|---|---|---|---|---|---|---|
| GW-ST-01 | Gateway | CRITICAL | test_gateway_stress_faults.py::test_done_without_completion_is_not_success | Empty completion is an error | DONE with no generated text is logged as success | gateway/app.py:179 |
| GW-ST-03 | Gateway | CRITICAL | test_gateway_stress_faults.py::test_malformed_event_after_first_token_is_not_success | Malformed streaming output is logged as an error | Malformed event is forwarded and request logged as success | gateway/app.py:183 |
| Q-ST-01 | Queue | CRITICAL | test_queue_filesystem.py::test_status_write_error_returns_a_controlled_failure | Controlled failure on STATUS write error | ENOSPC escapes the job handler; the EACCES scenario also escapes | b200/night_queue.py:800 |
| GW-ST-02 | Gateway | HIGH | test_gateway_stress_faults.py::test_cr_only_sse_can_be_aggregated | Valid CR-only SSE aggregates successfully | The proxy returns 502 | gateway/sse.py:11 |
| F4-ST-01 | F4 | HIGH | test_twin_edges.py::test_f4_nan_input_has_no_nonfinite_payload | Payload serializes as strict JSON | NaN propagates into the slope and breaks serialization | twin/f4_trend.py:85 |

The Windows-backed WSL mount also showed a transient missing STATUS.md under
concurrent read and replace. The harness records it as a scenario failure.
Its behavior on native Linux filesystems and DGX NFS remains unverified.

## Measured quick profile

WSL Linux quick run took 43.12 s and exited 1. Its regression slice reported
2 passed, 1 skipped, 5 xfailed. The repository test directory reported
193 passed, 2 skipped, 5 xfailed in 40.62 s. Hypothesis and promtool were
unavailable locally. The five expected failures remain strict.

The gateway drained, matched routed attempts to log records, and passed
the short resource checks. Both interrupted queue workers resumed without
repeating their completed step, and the stale synthetic listener was stopped.
The synthetic replay completed all 24 quick requests with 0 MiB observed RSS
growth. Raw quick evidence is under out/stress/quick-iio8bitf/.

The predeclared steady-load limits are at most +32 MiB RSS, +4 file
descriptors, +2 idle asyncio tasks and a drained inflight gauge. Replay uses
the same RSS allowance. The quick profile exercises smaller cohorts.
The full 10-minute ramp, 2,000 concurrent streams, 50 restarts, 30-minute
steady load and 24-hour replay compressed to eight minutes were not run.
No hardware benchmark was measured.

## Fixed in claude/stress-critical-fixes

| ID | Fix | Regression test |
|---|---|---|
| GW-ST-01 | `[DONE]` without any completion choice now fails with 502 and logs `status: error`. A normal empty completion (a choice with `finish_reason`) still succeeds. | `test_done_without_completion_is_not_success` |
| GW-ST-03 | The gateway decodes every streamed event, not only those before the first token, so a malformed event fails the request. This costs one JSON parse per token; gateway overhead must be re-measured on the next GPU run. | `test_malformed_event_after_first_token_is_not_success` |
| Q-ST-01 | Queue state writes that fail with `OSError` (full or unwritable disk) mark the running job failed and make the queue exit nonzero instead of crashing. | `test_status_write_error_returns_a_controlled_failure` |
| F4-ST-01 | F4 drops windows with missing or non-finite values instead of propagating NaN. | `test_f4_nan_input_has_no_nonfinite_payload` |

GW-ST-02 (CR-only SSE line endings, HIGH) is fixed in gateway/sse.py; test_cr_only_sse_can_be_aggregated is enabled with SSE delimiter unit tests.
The stress regression file was renamed to `test_gateway_stress_faults.py` so it no longer collides with `tests/test_gateway_faults.py`.
