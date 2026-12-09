# Acceptance gate review

- G6. For each latency p95, record the per-arm counts and suppress undersampled output as low n. Trace-paired TTFT still requires complete matching.
- G10. Apply v2's strict 5 ms and two-sided 2% gates. Preserve the raw acceptance verdict when the queue marks it inconclusive after failed controls. No changes to numerical limits.
- Files: `b200/night_queue.py`, `bench/b200_gateway_results.py`, `bench/gateway_results.py`, `tests/test_gateway_benchmark.py`.
- Windows full suite: `131 passed, 1 skipped in 15.18s`. Repeated verdict and report tests: `40 passed, 7 deselected in 1.65s`. No live GPU or Linux verification.
