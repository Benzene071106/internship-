# Ops Pre-flight pipeline status

Snapshot for 10 December 2026 IST. GitHub main was c08787e when checked. The System Pipeline diagram defines Stages 0–8. The later master prompt adds Stage 9. Each review branch below has its own test evidence and requires integration approval.

The 10 December DGX dry queue finished at 11:54 IST with **0 of 5 jobs completed** and three failed server starts. Its [published status](https://github.com/Benzene071106/internship-/blob/fd5bb254/results/dry-20261210/STATUS.md) records “server unstable.” The full queue, clean repeat measurements, and hardware acceptance are open. The older sweep was measured on a shared GPU. The 2048:64 points at concurrency 256 and 384 remain excluded from candidate F1 training pending clean repeats.

| Stage | Capability | Code and checks | Delivery and hardware evidence |
|---|---|---|---|
| 0 | GPU capacity measurement | `b200/full_sweep.sh`, `b200/loadtest.py`, `tests/test_b200*.py`, queue tests | Measurement tools are on main. The queue candidate has the additional sharing guard and evidence capture. The historical sweep is provisional. Clean repeats, crosscheck and gateway acceptance are open. |
| 1 | BurstGPT traffic | `twinpipe/burstgpt.py`, `configs/burstgpt_split.yaml`, `tests/test_burstgpt.py`, `docs/compression_table.md` | Split, loader and group definitions are on main. Replay sizing uses fit data. No eligible new replay measurements. |
| 2 | Replay and change events | `replay/`, `tests/test_replay.py`; recovery adds `tests/test_replay_recovery.py` | Replay is on main. Cancellation recovery is review pending at b25e955. Mock and CLI signal checks exist. Live replay remains open. |
| 3 | Collect and store telemetry | `gateway/` request JSONL and histograms, `exporter/` NVML metrics, `monitoring/prometheus.yml`; gateway and monitoring tests | Sources are on main. Partitioned Parquet storage and DuckDB joins are open (IN-21). No verified live recorder. |
| 4 | Detect SLO breaches | `monitoring/render_rules.py`, `monitoring/alertmanager.yml`, `tests/test_monitoring.py`; scorer on the detection review branch | Core live rules are on main. Group-count test correction and monitoring reliability additions are in review. Live alert delivery and native rule validation are open. |
| 5 | Incident lifecycle and post-incident review | Alertmanager webhook placeholder and `eval/score_detection.py` capture contract on the detection review branch | The receiver, topology grouping, auditable lifecycle and PIR output are open (IN-22). No scored live incidents. |
| 6 | Causal twin F1–F4 | `twin/f1_curves.py`, `twinpipe/policy.py`, `twinloop/`; F1, mechanism, audit, drift and simulation tests | B's initial F1 and T5/T6 mechanism and audit code are on main. The F1 candidate and drift, simulation and recalibration are in review. Validated F2/F3/F4 integration is open. |
| 7 | Four operational pillars | Observability, proactive alerts and goodput, incident management, resource governance. See gateway and monitoring tests, goodput review, incident and policy tickets. | Main has metrics, rules and policy sandbox foundations. Incident management, four-group ITL/goodput validation and reviewed quota enforcement are open. |
| 8 | Seven-page operator app | Overview, Observability, Warnings, Incidents, Governance, Pre-flight lab and Twin; operator app and dashboard integration tracked in IN-27 | Complete app and verified live dashboard links are open. |
| 9 | Controlled faults and detection scoring | `eval/chaos/`, `eval/score_detection.py`, `tests/test_chaos_stage9.py`, `tests/test_score_detection.py` | Review branches contain the mock-tested fault harness and synthetic scorer. Controlled DGX execution and scoring remain open. |

## Implementation choices and validation

- The gateway uses aiohttp and requests streaming upstream even for clients that ask for JSON. Its per-request stream timings supply TTFT and ITL for SLIs. The mock overhead benchmark and DGX acceptance are separate.
- Prometheus and Alertmanager deliver live SLO alerts outside the Parquet analysis path. Dashboard, incident and twin processing consume recorded evidence.
- The diagram specifies isotonic/PCHIP response curves. The shape-aware F1 candidate is awaiting review. On 25 eligible historical rows it reported 19.37% pooled throughput LOSO error and 43.16% pooled TTFT error. The 256:64 throughput fold also failed at 47.63%. The overall 30% gate remains failed.
- F2 needs a validated twin and auditable policy comparisons. F3 needs reproducible N-tenant Shapley blame with a non-load outcome. F4 needs fit-only demand estimation, uncertainty and first-breach warnings. Each has a separate Jira acceptance gate.

## Review and operating references

- [F1 comparison and raw evidence](https://github.com/Benzene071106/internship-/blob/a6027d9/docs/reviews/f1-generalization.md)
- [T5–T15 local Linux integration and evidence](https://github.com/Benzene071106/internship-/blob/codex/linux-handoff-validation/docs/reviews/linux-handoff-validation.md)
- [Queue guard and benchmark evidence candidate](https://github.com/Benzene071106/internship-/tree/codex/queue-candidate-burstgpt)
- [Adversarial validation and gateway freeze findings](https://github.com/Benzene071106/internship-/blob/46b3c60/docs/reviews/adversarial-validation.md)
- [Replay recovery validation](https://github.com/Benzene071106/internship-/blob/b25e955/docs/reviews/replay-interruption-recovery.md) — Windows and local Linux each 493 passed, 2 skipped (native monitoring binaries), 3 expected failures (frozen gateway defects).

Follow the [DGX runbook](https://github.com/Benzene071106/internship-/blob/912bd5b/docs/DGX_RUNBOOK.md). Set `REVIEW_HASH` from Harshit's explicit `queue-ready <hash>` approval and verify the detached worktree against fetched main. Apply the three-sample idle gate before any GPU launch. The historical commit references above identify evidence only. An offline plan is distinct from `DRY_RUN=1` without `--plan`, which launches GPU work.
