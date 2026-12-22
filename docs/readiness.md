# Readiness checklist

The 12-point definition of "industry-ready" that the project set itself, scored on 2026-12-22 by its authors. **Met** means it works and a test or a record shows it. Most evidence comes from mocks and one GPU host. No one outside the project has used or reviewed it.

**2 met, 9 partly met, 1 not met.**

| # | Requirement | State | What exists | What is missing |
|---|---|---|---|---|
| 1 | Every page-tier alert is SLO-based, has an owner and a runbook | Partly | Runbooks for all; TTFT burn-rate rules come from the SLO file | Owners. The error, stall and KV-cache pages are not SLO-based. |
| 2 | Paging works with the laptop and the twin off | Partly | Rules run in Prometheus and in Grafana Cloud | Proof that a page reaches a person |
| 3 | A dead-man's switch proves monitoring is alive | Partly | `Watchdog` rule and a heartbeat route | An external receiver that is configured and has been seen to fire |
| 4 | One click from metric to trace to log to runbook | Partly | Trace IDs in logs, runbook links in alerts, Jaeger and Loki in the demo | Links between the panels |
| 5 | GPU XID, ECC and throttle signals collected and alertable | Partly | ECC and throttle reasons exported; a throttle alert | XID errors. An ECC alert. |
| 6 | Fault scorecard: recall ≥ 90%, precision ≥ 80%, ≤ 1.5 pages per incident | Partly | [6 of 6 injected faults detected](evidence/drills.md), with times, on a mock | Precision and pages per incident. Real hardware. |
| 7 | Incidents stored durably, escalated, MTTA and MTTR tracked | **Met** | [SQLite store, deadline escalation, histograms](incident_lifecycle.md); tested by killing the process | |
| 8 | Tenants authenticate, are limited by tokens and get a cost report | Partly | Keys and OIDC, daily token budgets, a daily usage report | Per-minute token limits. Cost, not just tokens. |
| 9 | No prompt text in logs, SSO on all UIs, audit log for all changes | Partly | No prompt text; audit of authentication events | Browser SSO. Audit of configuration and policy changes. |
| 10 | One command starts the stack in under 10 minutes; CI tests the alert rules | **Met** | [The Docker smoke test](../monitoring/deploy/README.md) starts both stacks in CI; `promtool` tests | |
| 11 | Twin validated on unseen traffic, open-loop arrivals and cache changes; refuses on a configuration mismatch | **Not met** | F1 passed on unseen shapes. F2 blocks a mismatched configuration. | F2 v2 failed its B200 test and v3 is untested. No open-loop or cache validation. See [results](RESULTS.md#twin-features). |
| 12 | Architecture, decisions, SLO, on-call and threat-model documents | Partly | [Decisions](architecture_decisions.md) · [Threat model](threat_model.md) · [On-call](on_call.md) · [Scaling](kubernetes.md) | A person who owns the SLOs. An outside review. |

## Next, in order of value

1. Send a real page to a phone and keep the record (2, 3).
2. Collect XID errors and alert on ECC (5).
3. Run the fault scorecard with quiet periods, to measure false alarms (6).
4. Run J7, the F2 v3 test, when the GPU is free (11).
