# Benchmark audit 1

Phase 0 review. Main is `364b708`. Local validation includes `96b4121` (ASCII) and `f038c12` (replay clock). The published sweep snapshot is `origin/results` at `13158109e3cef666a2817c5668676605a99ae36c`. A pass requires evidence from the relevant workload and environment.

| Gate | Status | Evidence and next task |
|---|---|---|
| G1 | PARTIAL | Acceptance reads client streaming metrics in `bench/b200_gateway_results.py`. The load-test console table in `b200/loadtest.py` still shows histogram latency. Make its latency source explicit and keep streaming comparisons client-only. |
| G2 | PARTIAL | `drain_level` and the start cohort have mocked tests in `tests/test_b200.py`. Repeat and crosscheck reports still need to exclude invalid rows. Verify drains on the queue dry run. |
| G3 | PARTIAL | `poisson_schedule` and the ABAB workflow have tests. Check that generated artifacts label load mode and record seed. Hardware arrival-driven results are pending. |
| G4 | PARTIAL | `steps_for("repeats")` schedules three trials. The report needs eligible-trial filtering and the configured instability flag. |
| G5 | PARTIAL | `comparison_summary.json` records a TTFT delta. Add throughput and TTFT verdicts at the unchanged tolerances, then collect matched hardware evidence. |
| G6 | MISSING | No common minimum-n check in DGX benchmark reports. Add the 200-request rule and an explicit low-n status. |
| G7 | MISSING | Goodput evaluator pending. Read only available group SLOs. |
| G8 | MISSING | Prefix-cache accounting pending. Test vLLM counter deltas and missing metrics. |
| G9 | PARTIAL | Queue pins Git provenance. Load-test metrics include clocks and process-tree CPU. Complete version, flags, power limit and before/after memory capture with completeness flags. |
| G10 | PARTIAL | Local ABAB, delay, and control-plan tests pass. Audit exact threshold operators and propagate invalid controls to an inconclusive acceptance verdict. The live workload remains pending. |
| G11 | MISSING | Simulator, drift and validation harness pending. Use a synthetic M/D/1 check, followed by separate hardware and held-out evaluation by the authorized owner. |
| G12 | MISSING | Detection scorer and ground-truth injection fixture pending. No measured detection targets. |
| G13 | PARTIAL | The rule renderer has C=1 and C=60 tests and Watchdog. Inhibition and checker evidence pending. promtool is unavailable locally. |
| G14 | PARTIAL | Combined Windows `pytest -q` reported `126 passed, 1 skipped in 13.98s`. The replay fix passed 50 consecutive isolates. The combined head still needs Linux verification and an audit of timing-dependent tests. |
| G15 | PARTIAL | The rate baseline records the source commit. Audit seed, exact commands, and per-result data provenance before reporting new measurements. |
