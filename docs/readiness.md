# Readiness checklist

The 12-point definition of "industry-ready" that the project set itself, scored on 2026-12-22 by its authors. **Met** means it works and a test or a record shows it. Most evidence comes from mocks and one GPU host. No one outside the project has used or reviewed it.

**4 met, 7 partly met, 1 not met.**

| # | Requirement | State | What exists | What is missing |
|---|---|---|---|---|
| 1 | Every page-tier alert is SLO-based, has an owner and a runbook | Partly | [Every alert is listed with its runbook](alerts.md), and a test keeps the list complete. The latency pages come from the SLO file. | Owners. The pages for errors, stalls, the KV cache and the GPU are not SLO-based. |
| 2 | Paging works with the laptop and the twin off | Partly | Rules run in Prometheus and in Grafana Cloud. The notifier can ring a phone. [Steps](paging.md) | Proof that a page reached a person |
| 3 | A dead-man's switch proves monitoring is alive | Partly | `Watchdog` rule, a heartbeat route and [steps](paging.md#3-an-alarm-for-when-the-monitoring-dies) | An outside receiver that has been seen to raise the alarm |
| 4 | One click from metric to trace to log to runbook | **Met**, in the demo | A dot on the latency graph opens the trace, and the trace opens its log line. Alerts link their runbook. [The Docker smoke test](../monitoring/deploy/smoke.sh) follows the links. | The Grafana Cloud that watches the DGX has no traces or logs. |
| 5 | GPU XID, ECC and throttle signals collected and alertable | Partly | XID events, memory errors and throttle reasons are exported, with [three alerts](alerts.md#the-gpu) | The new exporter has not run on the DGX. No real GPU fault has been seen. |
| 6 | Fault scorecard: recall ≥ 90%, precision ≥ 80%, ≤ 1.5 pages per incident | Partly | [Three runs on a mock](scorecard.md). The third passed on all 32 events, which the rules had seen before. | [A real GPU](scorecard_gpu.md). Faults that someone else chose. |
| 7 | Incidents stored durably, escalated, MTTA and MTTR tracked | **Met** | [SQLite store, deadline escalation, histograms](incident_lifecycle.md); tested by killing the process | |
| 8 | Tenants authenticate, are limited by tokens and get a cost report | **Met** | Keys and OIDC, [tokens per minute and per day, and GPU cost by tenant](tenant_quotas.md) | |
| 9 | No prompt text in logs, SSO on all UIs, audit log for all changes | Partly | No prompt text. [Console single sign-on](oidc.md). The audit log records which configuration each start used, and Git who changed it. | A test against a real identity provider. Single sign-on for Grafana is only described. |
| 10 | One command starts the stack in under 10 minutes; CI tests the alert rules | **Met** | [The Docker smoke test](../monitoring/deploy/README.md) starts both stacks in CI; `promtool` tests | |
| 11 | Twin validated on unseen traffic, open-loop arrivals and cache changes; refuses on a configuration mismatch | **Not met** | F1 passed on unseen shapes. F2 blocks a mismatched configuration. | F2 v2 failed its B200 test, which was later found [invalid](evidence/j5_shared_gpu.md). F2 v3 and v4, random arrivals, the prefix cache, F3 v4 and F4 v3 have written plans and wait for the GPU. See [results](RESULTS.md#twin-features). |
| 12 | Architecture, decisions, SLO, on-call and threat-model documents | Partly | [Decisions](architecture_decisions.md) · [Threat model](threat_model.md) · [On-call](on_call.md) · [Scaling](kubernetes.md) | A person who owns the SLOs. An outside review. |

## Next, in order of value

1. [Send a real page to a phone](paging.md) and keep the record (2, 3). Fifteen minutes, two people.
2. Run J7, the F2 v3 test, before its queue gives up on 24 December (11).
3. [Run the fault scorecard on the B200](scorecard_gpu.md) and start the new GPU exporter there (5, 6).
4. Ask someone who has not read the rules to write the next faults (6).
5. Name an owner for every alert and SLO (1, 12).
