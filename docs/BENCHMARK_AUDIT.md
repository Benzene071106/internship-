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

## Same-day follow-up

- `115e04d` addresses repeat eligibility and instability, crosscheck scoring, and low sample counts in both reports. Synthetic Windows evidence only. G2, G4, G5 and G6 still need broader coverage or real workload evidence.
- `9b8cfd0` applies the fixed gateway boundaries and preserves both raw and effective verdicts when controls fail. It also applies the minimum sample count to gateway acceptance. G10 remains PARTIAL until hardware controls run.
- `a6157c1` labels load mode and records seeds. Its load-test table uses client streaming latencies and omits the capacity knee hint on open-loop runs. G1, G3 and G15 still need an end-to-end artifact review.
- Combined Windows `pytest -q`: `132 passed, 1 skipped in 12.08s`. Linux and DGX evidence remains pending. G7-G9 and G11-G13 retain the open tasks recorded above.

## Benchmark audit 2 — 10 December 2026, 22:00 IST

Audited fetched main `c08787e` and results `fd5bb254`. The [latest published dry attempt](https://github.com/Benzene071106/internship-/blob/fd5bb254/results/dry-20261210/STATUS.md) ended at 11:54:39 IST with 0/5 jobs complete and three failed server starts. Its [manifest](https://github.com/Benzene071106/internship-/blob/fd5bb254/results/dry-20261210/queue_manifest.json) records commit `c08787e`, FORCE=0, and “server unstable.” The operator reported three later samples at 16:48 IST, five seconds apart, with 49,325–49,343 MiB used and 97% utilization. Those samples fail the launch gate; they are a historical observation, not a current device reading. The earlier published sweep remains provisional shared-GPU evidence. This audit adds no DGX measurements and uses no held-out traffic.

MET means the stated gate is established for the evidence scope named here. PARTIAL includes implemented checks that still need qualifying results, and failed subchecks where called out. MISSING means the required evidence is unavailable.

| Gate | State | Evidence and next task |
|---|---|---|
| G1 Streaming latencies | PARTIAL | The harness reports client-side streaming samples and the ABAB comparator reads them. Audit the time source and usage fields in new matched artifacts on IN-4. |
| G2 Isolation and cohorts | PARTIAL | Tests cover drain and start cohorts; the [review fix for replay eligibility](https://github.com/Benzene071106/internship-/commit/2a5fb09) excludes invalid baseline rows. Verify drain, valid sample counts and invalid-row exclusions through a successful queue (IN-3/4/7/9/10). |
| G3 Arrival-driven experiment | PARTIAL | Seeded Poisson, load-mode labels and synthetic open-loop validation exist. Run eligible arrival-driven arms, retain seed and planned/sent counts, and label every table by load mode (IN-4/8/31). |
| G4 Repeat stability | PARTIAL | Repeat eligibility, median/min–max and the >10% instability rule have software coverage. Collect at least three eligible trials per configuration and keep excluded trials visible (IN-4/19). |
| G5 Native crosscheck | PARTIAL | Comparison software is prepared. Compare matched 256:64 results at c=64 and c=384 against the unchanged ±10% throughput and ±15% TTFT p95 limits (IN-4). |
| G6 Minimum sample size | PARTIAL | Report gating is implemented for repeat/crosscheck and acceptance paths. Verify n ≥ 200 for every published p95 or label it low n (IN-4). |
| G7 Goodput | PARTIAL | The [probe exclusion and goodput tests](https://github.com/Benzene071106/internship-/blob/46b3c60/docs/reviews/adversarial-validation.md) are in review. Four-group ITL targets and eligible real replay remain prerequisites (IN-13/32). |
| G8 Prefix-cache evidence | PARTIAL | The [T16 queue candidate](https://github.com/Benzene071106/internship-/tree/codex/queue-candidate-burstgpt) has counter-delta and missing-metric fixtures. Review and collect actual per-run hit rates, disabled markers or flagged nulls (IN-17). |
| G9 Environment evidence | PARTIAL | The failed manifest identifies its checkout; T16 adds environment capture outside measurement. Verify complete flags, versions, power, clocks, memory snapshots and EngineCore CPU in qualifying arms (IN-4/17). |
| G10 Gateway acceptance | PARTIAL | ABAB noise, verdict logic and control tests exist. Both controls and live ABAB arms are absent from the failed attempt. Keep <5 ms TTFT, 2% ITL/e2e/throughput and <50% CPU limits. A/A needs absolute Δ <3 ms and delay10 needs 7–13 ms, with the existing verdict rules and control-failure handling (IN-3/4). |
| G11 Twin quality | PARTIAL | The [synthetic M/D/1 check](https://github.com/Benzene071106/internship-/blob/codex/linux-handoff-validation/docs/reviews/t8-openloop.md) met the 3% gate at 0.0070% relative error. [F1 historical LOSO](https://github.com/Benzene071106/internship-/blob/a6027d9/docs/reviews/f1-generalization.md) measured 19.37% pooled throughput error, but 43.16% TTFT and 47.63% for one throughput fold fail the fixed 30% gate. Review F1 and collect independent eligible calibration, knee/OOD and interval evidence (IN-18/31). |
| G12 Detection scoring | PARTIAL | [Synthetic matching and scoring](https://github.com/Benzene071106/internship-/blob/codex/detection-scoring/docs/reviews/t10-detection-scoring.md) exist. The monitoring stress has no live fault ground truth; calculate precision, recall, median/p90 MTTD and compression by type after a reviewed measured fault run (IN-30). |
| G13 Alerting | MET — laptop review | [Native and end-to-end evidence](https://github.com/Benzene071106/internship-/blob/3d83fef/docs/reviews/monitoring-stress.md) verifies pinned validators, four groups, Watchdog, inhibition, and real loopback delivery/recovery. The run stored 156 synthetic receipts and matched 24 firing/resolved episodes. Deployment timing, scrape targets, paging and heartbeat provider remain open under IN-29. |
| G14 Code quality | PARTIAL | [Latest monitoring review](https://github.com/Benzene071106/internship-/blob/3d83fef/docs/reviews/monitoring-stress-windows-pytest.txt) has 181 Windows passes with native validators. The older adversarial stack passed 486 on Windows and WSL with two skips and three expected failures. These are different heads. Recheck the selected final stack on both OSs and repeat the timing-sensitive cases; IN-14–16 remain frozen (IN-6/29). |
| G15 Reproducibility | PARTIAL | The dry-run failure and laptop checks are commit-linked. Publish exact commands, seeds, inputs and per-arm artifact paths for a qualifying run, including a run-to-review-hash mapping (IN-4/17/28). |
| G16 No neighbour load | MISSING | Three idle samples prove startup conditions only. No qualifying same-window neighbour evidence was published. Use an exclusive slot or document process-level overlap across each measurement; label shared-GPU results with that evidence, and keep the historical 2048:64 c=256/384 points out of F1 training (IN-2/19). |

The next hardware decision is an approved clean slot and a passing five-job dry queue. Track work against the referenced issues. Laptop validation supports the named review commits; it cannot close gates that require real measurements. See the dated operator requests in [DGX_REQUESTS.md](DGX_REQUESTS.md).

## Benchmark audit 3 — 11 December 2026 IST

Scheduled checkpoint 05:00 IST. The automation was delivered at 09:52 IST on the scheduled date, so the evidence was checked then.

Re-fetched GitHub main at `c08787e972af0b352ad946a7b4b2ff88fcf5f789` and results at `fd5bb254d9bade33b0ccc8e88a4039d02205a9e5`. Both match Audit 2. The result tree contains the historical sweep, the 8 December dry-run artifacts, and the [10 December failed dry queue](https://github.com/Benzene071106/internship-/blob/fd5bb254/results/dry-20261210/STATUS.md). That queue completed 0 of 5 jobs after three server starts. The published record contains no later dry run, clean repeats or full benchmark. The latest operator sample in this audit record is from 10 December and cannot establish current GPU readiness.

| Gates reviewed | Disposition |
|---|---|
| G1–G10 and G15 | PARTIAL, as in Audit 2. Require the reviewed dry queue to pass and publish raw data and provenance from eligible runs. Four-group ITL SLOs remain open for G7. |
| G11 | PARTIAL. The synthetic M/D/1 check passed. Historical F1 TTFT LOSO error of 43.16% and the 256:64 throughput fold at 47.63% still exceed the 30% limit. |
| G12 | PARTIAL. Synthetic scoring exists. The published results lack a qualifying live fault run and matched ground truth. |
| G13 | MET for the laptop review scope at `3d83fef`. Deployed scrapes, timing, paging and heartbeat-provider evidence remain open. |
| G14 | PARTIAL. The recorded Windows and Linux results refer to different review heads. The final selected stack still needs verification on both OSs. |
| G16 | MISSING. The published evidence has no qualifying same-window neighbour-load record. The two suspect historical points remain excluded. |

Gate states did not change. Use the dated [operator requests](DGX_REQUESTS.md) after an explicit queue-ready approval and a fresh idle check. Keep the failed attempt as diagnostic evidence and preserve raw data and run identifiers for the next reviewed attempt.
