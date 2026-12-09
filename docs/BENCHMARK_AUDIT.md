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
| G16 | MISSING | No neighbour GPU load during measurement. A pre-launch idle check is required but establishes startup conditions only. Attach same-window process-level neighbour activity or evidence of an exclusive slot. If unavailable or if neighbour load overlaps, mark the gate unverified or failed respectively. |

## Shared-GPU evidence and fit exclusions, 2026-12-09 13:05 IST

**No queue ran and no real benchmark data was produced on 9 December as of this update.** The following evidence is operator-reported and was not independently collected.

- Operator samples (IST): 12:40, 101,935 MiB and 98% utilization; 12:45, 6.9 GB and 70-78%; 12:57, 24.7 GB and 98%; 13:01, 0 MiB and 0%. Harshit reports our processes were inactive apart from zombies. The prior night's `gpu_monitor.log` reportedly shows a second job at 12:33-12:43 UTC.
- Published data reference `1315810:results/sweep/points_p2048_o64.csv`. **Exclude shape 2048:64 at c=256 and c=384 from F1 fitting until clean repeats confirm the points.** The published CSV confirms approximately 220 and 222 tok/s at those levels versus 322 at c=192 and 318 at c=512. The throughput difference and the shared-device observations motivate the exclusion. They do not prove the individual cause.
- Label other published sweep rows **measured on a shared GPU**. Any shared-GPU result is published with its neighbour-load evidence, observation interval and source. Missing attribution is labelled **neighbour load unverified**. Keep suspect points available for diagnostics.
- The current memory-only GPU gate cannot establish G16. The runbook requires three consecutive idle samples before launch. For measurements, retain process-level evidence or use an approved exclusive slot.


## Same-day follow-up

- `115e04d` addresses repeat eligibility and instability, crosscheck scoring, and low sample counts in both reports. Synthetic Windows evidence only. G2, G4, G5 and G6 still need broader coverage or real workload evidence.
- `9b8cfd0` applies the fixed gateway boundaries and preserves both raw and effective verdicts when controls fail. It also applies the minimum sample count to gateway acceptance. G10 remains PARTIAL until hardware controls run.
- `a6157c1` labels load mode and records seeds. Its load-test table uses client streaming latencies and omits the capacity knee hint on open-loop runs. G1, G3 and G15 still need an end-to-end artifact review.
- Combined Windows `pytest -q`: `132 passed, 1 skipped in 12.08s`. Linux and DGX evidence remains pending. G7-G9 and G11-G13 retain the open tasks recorded above.

- G14 cross-platform follow-up at 920385e. Windows and local WSL Linux each reported 217 passed and 2 skips. Both native checks were unavailable. This is laptop evidence only.
