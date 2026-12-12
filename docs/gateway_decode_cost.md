# Gateway stream decode cost

CPU-only loopback comparison of gateway source at `360fbde` and the PR #41
review head `bf08521`. The latter decodes each streamed SSE event and
checks for completion choices. The workload used well-formed SSE and
measured the whole gateway change.

| Metric | Before | After | After minus before |
|---|---:|---:|---:|
| Completed requests | 5,000 | 5,000 | 0 |
| Client TTFT p50 | 22.57 ms | 22.71 ms | +0.14 ms |
| Client TTFT p95 | 33.04 ms | 30.81 ms | -2.22 ms |
| Client end-to-end p50 | 520.45 ms | 520.52 ms | +0.07 ms |
| Client end-to-end p95 | 607.31 ms | 606.73 ms | -0.58 ms |
| Gateway CPU, percent of one core | 28.98% | 32.29% | +3.32 percentage points |
| Gateway CPU time per request | 1.224 ms | 1.364 ms | +0.140 ms |
| Completed requests per second | 236.73 | 236.75 | +0.02 |

Latency deltas subtract the corresponding pooled before percentile from
the after percentile. The p95 was lower on this run. The test has two
batches per revision, so it cannot establish a repeatable p95 speedup.

## Workload and accounting

The existing [overhead bench](../bench/gateway_overhead.py) provided the
mock upstream, timed SSE frames, child-process startup and health checks,
and gateway-only CPU sampler. The load driver sent fixed batches at
128 concurrent streams with the same seeds on both revisions. Each response
carried 64 output tokens in 1–4-token events. The mock used a 20 ms mean event
interval with up to 30% jitter.

The order was before, after, after, before, with 2,500 measured requests
per batch. Each gateway process first handled 128 discarded warm-up
requests. The load generator, shared mock, and gateway ran in separate
processes. Gateway CPU is process user plus system CPU time divided by
elapsed measurement time. Every measured request received all 64 tokens
and a DONE marker. WSL2 Linux, CPython 3.12.7, uvloop disabled.

| Batch | Version | Measured requests | Wall seconds | Gateway CPU seconds |
|---|---|---:|---:|---:|
| 1 | Before | 2,500 | 10.555 | 3.16 |
| 2 | After | 2,500 | 10.556 | 3.44 |
| 3 | After | 2,500 | 10.563 | 3.38 |
| 4 | Before | 2,500 | 10.566 | 2.96 |

These results describe the laptop mock workload. They do not measure
vLLM or DGX acceptance.

[PR #41](https://github.com/Benzene071106/internship-/pull/41)
