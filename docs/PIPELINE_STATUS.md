# Ops Pre-flight pipeline status

Review snapshot for 9 December 2026. The queue-ready reference is `c999da3`. Review-branch code is identified below. ?Hardware? means evidence from an actual DGX operation, not from Windows, Linux unit tests or mocks. The status supplied at 13:05 IST states that no queue ran and no new benchmark data was produced that day.

## Stages 0-9

The master prompt fixes the numbering for Stages 0 and 9. The replay task also identifies Stage 2 change events. The other row descriptions are working associations with the visible components. The numbered System Pipeline v2 diagram was not present in the reviewed checkout, so those associations need confirmation.

| Stage | Capability | Code and tests | Status | Verified on hardware |
|---|---|---|---|---|
| 0 | Closed-loop capacity measurement | `b200/full_sweep.sh`, `b200/loadtest.py`, `tests/test_b200.py`, `tests/test_b200_shell.py` | Partial. Corrected data, eligibility and shared-GPU evidence still needed. | Historical published sweep only. See exclusions and caveats in BENCHMARK_AUDIT.md. |
| 1 | Gateway and live metrics (working association) | `gateway/`, `exporter/`, `monitoring/prometheus.yml`, `tests/test_gateway.py`, `tests/test_monitoring.py` | Built locally. | Existing user-reported acceptance dry-run behavior prompted redesign. Current acceptance unverified. |
| 2 | Replay and change events | `replay/driver.py`, `tests/test_replay.py` | Built locally. Run indices and compression are traceable. | Fit replay validation pending. |
| 3 | SLO alerting (working association) | `monitoring/render_rules.py`, `monitoring/alertmanager.yml`, `tests/test_monitoring_reliability.py` | Partial. Rules, inhibition, Watchdog and optional Telegram are implemented. | Native validation and receiver delivery pending. |
| 4 | Incident management (working association) | `monitoring/alertmanager.yml`, `eval/score_detection.py`, `tests/test_score_detection.py` | Partial. Capture contract and scorer are implemented. The incident receiver is a placeholder. | Pending. |
| 5 | Analysis recording and Parquet (working association) | Gateway JSONL and replay events exist under `gateway/` and `replay/`. | Partial. A separate recorder-to-Parquet path was not found in the reviewed checkout. | Pending. |
| 6 | Response curve fitting and compatibility (working association) | `twinpipe/curves.py`, `twinloop/mechanism.py`, `tests/test_pipeline.py`, `tests/test_twinloop_mechanism.py` | Partial. The v2 fitter adapter and fit filtering belong to the integration owner. | Only historical sweep evidence available. |
| 7 | Open-loop validation and governance (working association) | `twinloop/openloop.py`, `eval/openloop_validate.py`, `twinpipe/policy.py`, `tests/test_twinloop_openloop.py` | Partial. DES checks passed on synthetic data. Live enforcement and paired replay evidence are pending. | Pending. |
| 8 | Drift and recalibration (working association) | `twinloop/drift.py`, `twinloop/audit.py`, `twinloop/recalibrate.py`, corresponding `tests/test_twinloop_*.py` | Built in-process with fakes. External data ingestion and active model integration are pending. | Pending. |
| 9 | Controlled faults and ground-truth detection scoring | `eval/chaos/`, `eval/score_detection.py`, `tests/test_chaos_stage9.py`, `tests/test_score_detection.py` | Partial. Tests used mocks and synthetic captures. | No fault run or scored live incident. |

## Twin functions and pillars

| Function or pillar | Code and tests | Status | Verified on hardware |
|---|---|---|---|
| F1 response curves | `twinpipe/curves.py` and `tests/test_pipeline.py`; T5/T8 model protocols and validation | Partial. Apply the documented exclusions before fitting; held-out, OOD and leave-one-shape-out evidence pending. | Historical input points only. |
| F2 pre-flight gate | `twinpipe/policy.py`, `twinloop/mechanism.py`, `twinloop/audit.py`, their tests | Partial. Existing policy sandbox plus compatible/auditable interfaces. Live F2 adapter and verdict wiring pending. | Pending. |
| F3 Shapley blame | Defined in the master prompt. The reviewed checkout has no v2 N-tenant implementation or test. | Planned. | Pending. |
| F4 forecast | Person B integration. No v2 forecast adapter or tests in the reviewed checkout. | Planned. | Pending. |
| Unified observability | Gateway request logs and metrics, Prometheus config, NVML exporter, loadtest summaries | Partial pending monitored replay and provenance. | Historical reported telemetry only. |
| Proactive ops | Alert rules, Watchdog, goodput, drift and shadow approval | Partial. BurstGPT SLOs, actual alert delivery and recalibration data pending. | Pending. |
| Incident management | Alertmanager routes, scorer and fault-plan tests | Partial. Incident receiver and scored captures pending. | Pending. |
| Resource governance | Policy sandbox, mechanism guard, append-only audit and operator-approved re-sweep proposals | Partial. Production enforcement and F2 integration pending. | Pending. |

The live alert path stays in gateway, Prometheus and Alertmanager. The scorer, simulator and audit store run outside that path. No code under Person B's protected paths is part of this review candidate.
