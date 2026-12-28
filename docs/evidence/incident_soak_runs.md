# Runs of the soak with a fake model

A push that changes this file starts a run of about 5 hours on GitHub Actions. [Plan and pass marks](incident_soak_prereg.md).

| Run | Started | Result |
|---:|---|---|
| 1 | 28 December 2026, 5.1 hours, commit 69d9346 | **FAIL** on one mark: one page was still open at the end. [Data](incident_soak_run1.json) |
| 2 | 28 December 2026, commit to follow | running. Same marks; it also records every 15 s what Prometheus fires. |

## Run 1

Passed: all 36 faults paged and all 6 tickets opened. No false page, 1.08 pages per fault, one Jira ticket for each of 66 incidents, closed with its incident. Memory of the three notifiers and the Gateway that was never stopped rose by at most 0.04 MiB per hour.

**Failed:** the third `hang` in stack 1 opened `GatewayStalled` for both teams at 15:35 UTC. Only one of its two alerts was resolved. The incident was still open 90 minutes later, at the end. The first two hangs resolved within 4 minutes.

The cause is not known. Either Prometheus kept firing for one team, or the message that it was over was lost between Alertmanager and the notifier. Run 1 did not record which one, so run 2 does. Neither the marks nor the alert rules were changed.
