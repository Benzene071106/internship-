# Claims audit at `1ba7595`

The numeric checker reads `docs/RESULTS.md` and checks the cited literals in Git. It does not verify the surrounding assertion, the units, that the value came from the intended row, or the contents of README and other documents. For example, matching a decimal in the drill report does not prove that it is the named scenario's notification time. [Checker](../../scripts/check_results_numbers.py)

## Claims with missing or partial evidence

| Claim at the audited revision | Evidence gap |
|---|---|
| README opening policy claim, mock-demo measurements, coverage, fit improvement, capped wait, priority-only comparison and approximate demo runtime | There is a runnable prototype, but no tracked output for this specific legacy demo run. The later CPU fairness experiment is a different experiment. [README](../../README.md) · [Fairness evidence](../evidence/fairness.md) |
| RESULTS incident history, original hang miss and initial timeout count | The original raw drill JSON lives in an earlier commit. The current drill JSON records the re-drill. The timeout count is transcribed in the current Markdown report. [First drill evidence](https://github.com/Benzene071106/internship-/blob/fee4bc7/docs/evidence/drills.json) · [Current drill evidence](../evidence/drills.md) |
| RESULTS real DGX telemetry, shared-card attribution, and Grafana live display | The operator record includes metric and remote-write counter excerpts. No raw host scrape, GPU process listing, or Grafana query capture is committed for those observations. The recurring remote-write topology is supported by the operator record. [Telemetry record](../evidence/real_telemetry.md) |
| RESULTS watcher retries, memory readings, co-tenant ownership, and final refusal | The committed table transcribes the operator logs. The original watcher log, full NVML log, and process listing are absent from the audited tree. The recorded status applies to that dated session. [GPU access record](../evidence/gpu_access.md) |
| RESULTS sealed BurstGPT holdout was never used | The evaluation protocol records which partition it used and how it split FIT. The repo contains no access log covering every analysis session, so the universal claim is stronger than the committed run protocol. [Forecast protocol](../f4_v2_results.md) |
| Dry-run cross-check, cache, and control results, including the cross-check verification status in known limits | The Markdown records hardware observations and describes report paths. Several raw manifests, per-request samples, and log windows live outside this checkout or on the results branch. [Cross-check diagnosis](../crosscheck_diagnosis.md) · [Cache audit](../prefix_cache_audit.md) · [Known limits](../known_limits.md) |
| CPU gateway decode-cost deltas and mock fairness repeats | The committed tables contain the measurements and protocol. Per-request timing output and CPU sample files are absent from the audited tree. [Decode-cost report](../gateway_decode_cost.md) · [Fairness report](../evidence/fairness.md) |
| F1 fits, BurstGPT compression, F3 attribution and F4 forecast figures | The result tables and reproduction details are committed. Some raw inputs are pinned in Git history or external traces, and the generated per-origin or per-request outputs are absent from this tree. [F1 report](../f1_fit_report.md) · [Compression](../compression_table.md) · [F3 report](../f3_burstgpt.md) · [F4 protocol](../f4_v2_results.md) |
| Earlier suite counts and stress-run outcomes | The handoff notes and audit reports include summaries and reproducers. Standalone raw output is committed for the F1 gate checks, while the related early Windows runs, repeated isolation runs, and stress suite totals are recorded as prose. [Handoff log](../codex_log.md) · [Benchmark audit](../BENCHMARK_AUDIT.md) · [Stress report](../stress_report.md) · [Example committed pytest output](f1-gate-reporting-pytest.txt) |
| DGX queue, F1 grid and drill time estimates | These are estimates or operating instructions. They have no matching elapsed-time evidence for the proposed full runs. [GPU session](../gpu_session.md) · [F1 protocol](../f1_clean_confirmation_protocol.md) · [Reviewer walkthrough](../../README.md#reviewer-walkthrough) |
| Planning and review documents that describe progress as complete, verified, or pending | These describe the named date or branch. Where the text only cites a person, handoff or local path, there is no independent evidence file in this revision. [Decisions](../DECISIONS.md) · [Project plan](../MASTER_PROMPT.md) · [Review notes](./) |

The submission's feature descriptions generally refer to implementation or fixture evidence. The audit found three wording errors with direct counterevidence. The operator app had merged at the audited revision. The GPU launch gate samples a short window and cannot prevent subsequent contention. A rule with no hold has no configured alert delay, but its notification can still arrive after evaluation. [Operator app commit](https://github.com/Benzene071106/internship-/commit/aaae3bc) · [GPU session](../gpu_session.md) · [Drill table](../evidence/drills.md)

## Numbers the checker does not cover

Within RESULTS, the uncited numeric literals embedded in identifiers or words include percentiles, B200, W3C, HTTP 504s, and 5xx. Spelled-out quantities also bypass the numeric check, including the production-rule hold, production timeout, and availability rule count. These last quantities have related evidence in the drill report. The checker compares a literal only, so the cited form `[98.0](... )%` checks the number without the percent unit. [Submission results](../RESULTS.md) · [Drill report](../evidence/drills.md)

The inventory below lists source line numbers for every numeric-bearing line outside RESULTS in the audited UTF-8 text files. It includes documentation figures, evidence files, snippets, and numeric identifiers. Consecutive lines are shown as ranges. A location in this inventory means the checker did not read that line as a claim. It does not imply the claim lacks evidence.

| Source | Lines containing digits |
|---|---|
| [README.md](../../README.md) | 3?6, 10, 17, 26, 31, 39, 44, 46?49, 60, 62?63, 70, 79, 83?86, 91, 94, 97, 99, 102?103, 106?107, 109, 121?123, 126, 130, 134?135, 138, 144, 153, 167, 173, 177, 179?181, 194?195, 202?203, 205?206 |
| [docs/BENCHMARK_AUDIT.md](../../docs/BENCHMARK_AUDIT.md) | 1, 3, 7?21, 25?28 |
| [docs/DECISIONS.md](../../docs/DECISIONS.md) | 3?4, 6 |
| [docs/DGX_REQUESTS.md](../../docs/DGX_REQUESTS.md) | 3, 5?7 |
| [docs/MASTER_PROMPT.md](../../docs/MASTER_PROMPT.md) | 1?3, 5, 7, 10?14, 16?24, 27, 29?31, 33?35, 37?40, 42?50, 52?68, 70, 72, 75, 82?105, 107 |
| [docs/app.md](../../docs/app.md) | 7, 9?10, 25?27, 42, 47?48, 50, 61?63 |
| [docs/branch_protection.md](../../docs/branch_protection.md) | 5?8 |
| [docs/codex_log.md](../../docs/codex_log.md) | 3?12 |
| [docs/compression_table.md](../../docs/compression_table.md) | 4, 6, 8?11, 15?18, 22?24, 28, 32 |
| [docs/console.md](../../docs/console.md) | 3?4, 7, 10, 16?17, 22?25 |
| [docs/crosscheck_diagnosis.md](../../docs/crosscheck_diagnosis.md) | 1, 3, 5, 7?8, 10, 12, 14, 18, 20?24, 26, 28, 32, 34, 36, 38, 40?41, 46?51 |
| [docs/evidence/drills.json](../../docs/evidence/drills.json) | 3?4, 9, 16?17, 19?20, 23?28, 33, 39, 41?42, 45?50, 55, 62?63, 65?66, 69?74, 79, 86?87, 89?90, 93?98, 103, 109, 111?112, 115?120, 125, 131, 133?134, 137?142 |
| [docs/evidence/drills.md](../../docs/evidence/drills.md) | 5, 9?14, 18?19, 21, 23, 26, 28 |
| [docs/evidence/f2_backtest.json](../../docs/evidence/f2_backtest.json) | 2, 4?5, 8?11, 14?21, 25?30, 36?41, 47?52, 58?63, 69?74, 80?85, 91?96, 102?107, 113?118, 124?129, 135?140, 146?151, 157?162, 168?173, 179?184, 190?195, 201?206, 212?217, 223?228, 234?239, 245?250, 256?261, 267?272, 278?283, 289?294, 300?305, 311?316, 322?327, 333?338, 344?349, 355?360, 366?371, 377?382, 388?393, 399?404, 410?415, 421?426, 432?437, 443?448, 454?459, 465?470, 476?481, 487?492, 498?503, 509?514, 520?525, 531?536, 542?547, 553?558, 564?569, 575?580, 586?591, 597?602, 608?613, 619?624, 630?635, 641?646, 652?657, 663?668, 674?679 |
| [docs/evidence/f2_backtest.md](../../docs/evidence/f2_backtest.md) | 1, 3, 5, 9?15, 19?21 |
| [docs/evidence/fairness.md](../../docs/evidence/fairness.md) | 3, 5, 7?14, 16, 32, 34, 37, 39?41, 48, 50?51, 53 |
| [docs/evidence/gpu_access.md](../../docs/evidence/gpu_access.md) | 1, 3, 5, 7, 11?16, 20 |
| [docs/evidence/real_telemetry.md](../../docs/evidence/real_telemetry.md) | 1, 3, 8, 12?15, 18, 23?24, 26 |
| [docs/evidence/submission_checks.md](../../docs/evidence/submission_checks.md) | 3, 5?7, 9, 11, 13, 17 |
| [docs/evidence/usage.md](../../docs/evidence/usage.md) | 3, 5?6 |
| [docs/f1_clean_confirmation_protocol.md](../../docs/f1_clean_confirmation_protocol.md) | 1, 3, 7?9, 15?16, 20, 22, 26, 28, 32, 34 |
| [docs/f1_clean_sweep_job_proposal.md](../../docs/f1_clean_sweep_job_proposal.md) | 1, 3, 7?11, 14, 16, 18?20, 22 |
| [docs/f1_fit_report.md](../../docs/f1_fit_report.md) | 1, 3, 5, 7, 9, 11, 13, 15, 19, 21?27, 33?36, 40, 44?63, 65, 69, 71, 75 |
| [docs/f2_preflight.md](../../docs/f2_preflight.md) | 1, 9, 11, 16?18, 21 |
| [docs/f3_blame.md](../../docs/f3_blame.md) | 1, 6, 9, 11 |
| [docs/f3_burstgpt.md](../../docs/f3_burstgpt.md) | 1, 5?7, 9?11, 15, 17?20 |
| [docs/f4_trend.md](../../docs/f4_trend.md) | 1, 5?7, 13?27, 31?35 |
| [docs/f4_v2_results.md](../../docs/f4_v2_results.md) | 1, 5?11, 15?18, 24?39, 41, 43?46, 54?61, 65, 67, 69?72, 74, 77?78 |
| [docs/gateway_control_brackets.md](../../docs/gateway_control_brackets.md) | 3, 5?6, 14?15, 21?22, 24 |
| [docs/gateway_decode_cost.md](../../docs/gateway_decode_cost.md) | 3?4, 10?17, 20?21, 28?30, 32?33, 36?37, 41?44, 49 |
| [docs/gpu_session.md](../../docs/gpu_session.md) | 1, 20, 26?29, 31, 33, 35, 39, 41, 45?50, 52, 54, 60 |
| [docs/guidellm_crosscheck.md](../../docs/guidellm_crosscheck.md) | 4, 9, 14?15, 25?26, 30?31, 33, 38, 43?44, 46, 48?49 |
| [docs/incident_lifecycle.md](../../docs/incident_lifecycle.md) | 3, 7 |
| [docs/incident_notify.md](../../docs/incident_notify.md) | 3, 11, 33?34, 43?44, 46 |
| [docs/itl_slo_rationale.md](../../docs/itl_slo_rationale.md) | 3, 5?8, 10, 12, 14?15, 17, 19, 21?52, 54, 56?59, 61, 63?64 |
| [docs/known_limits.md](../../docs/known_limits.md) | 3?6, 8 |
| [docs/live_mode.md](../../docs/live_mode.md) | 6, 9, 16, 32, 38 |
| [docs/live_shape_metrics.md](../../docs/live_shape_metrics.md) | 9, 17?19, 23, 31?33, 37, 39, 43?44, 50?52 |
| [docs/missing_ttft_cause.md](../../docs/missing_ttft_cause.md) | 3?5, 15, 20 |
| [docs/prefix_cache_audit.md](../../docs/prefix_cache_audit.md) | 3, 7?10, 14?15, 17?18, 23, 27 |
| [docs/proactive_ops.md](../../docs/proactive_ops.md) | 9?12, 21 |
| [docs/replay_stream.md](../../docs/replay_stream.md) | 9, 11, 22 |
| [docs/reviews/acceptance-gate.md](../../docs/reviews/acceptance-gate.md) | 3?6 |
| [docs/reviews/benchmark-comparison.md](../../docs/reviews/benchmark-comparison.md) | 3?7 |
| [docs/reviews/benchmark-provenance.md](../../docs/reviews/benchmark-provenance.md) | 3?6 |
| [docs/reviews/f1-clean-sweep.md](../../docs/reviews/f1-clean-sweep.md) | 1, 3, 8, 11, 16?17, 20, 22 |
| [docs/reviews/f1-gate-linux-pytest.txt](../../docs/reviews/f1-gate-linux-pytest.txt) | 1?5 |
| [docs/reviews/f1-gate-reporting-pytest.txt](../../docs/reviews/f1-gate-reporting-pytest.txt) | 2?8, 11?17 |
| [docs/reviews/f1-gate-windows-pytest.txt](../../docs/reviews/f1-gate-windows-pytest.txt) | 1?3, 6?8, 10?24, 26?29 |
| [docs/reviews/incident-lifecycle.md](../../docs/reviews/incident-lifecycle.md) | 3, 10?15, 18, 20 |
| [docs/reviews/phase0.md](../../docs/reviews/phase0.md) | 1, 3?5 |
| [docs/reviews/t5-mechanism.md](../../docs/reviews/t5-mechanism.md) | 1, 7 |
| [docs/reviews/t6-audit.md](../../docs/reviews/t6-audit.md) | 1, 5 |
| [docs/runbooks/GatewayServerErrors.md](../../docs/runbooks/GatewayServerErrors.md) | 3, 5?9 |
| [docs/runbooks/GatewayStalled.md](../../docs/runbooks/GatewayStalled.md) | 3, 5?9 |
| [docs/runbooks/GatewayTTFTBurn.md](../../docs/runbooks/GatewayTTFTBurn.md) | 3?7 |
| [docs/runbooks/HostDiskWillFillIn4h.md](../../docs/runbooks/HostDiskWillFillIn4h.md) | 1, 3, 5?9 |
| [docs/runbooks/HostMemoryWillExhaustIn1h.md](../../docs/runbooks/HostMemoryWillExhaustIn1h.md) | 1, 3, 5?9 |
| [docs/runbooks/KVCacheWillSaturateIn10m.md](../../docs/runbooks/KVCacheWillSaturateIn10m.md) | 1, 3, 5?9 |
| [docs/runbooks/RequestQueueBuilding.md](../../docs/runbooks/RequestQueueBuilding.md) | 3, 5?9 |
| [docs/runbooks/Watchdog.md](../../docs/runbooks/Watchdog.md) | 3?7 |
| [docs/spatial.md](../../docs/spatial.md) | 3 |
| [docs/stress_report.md](../../docs/stress_report.md) | 11?15, 23?25, 31?32, 34?35, 37?38, 45?48, 50 |
| [docs/tenant_quotas.md](../../docs/tenant_quotas.md) | 5 |
| [docs/tracing.md](../../docs/tracing.md) | 8, 21, 27 |
