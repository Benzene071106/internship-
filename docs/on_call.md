# On-call guide

For two people running one service. First [make a page reach your phone](paging.md). Names and times are proposals until the team agrees on them.

## Rota

**Draft of 2026-12-23. Not in force until the names are filled in and [the test page](paging.md#4-prove-it-and-keep-the-proof) has rung both phones.**

| Role | Who | Phone or topic set up | Does |
|---|---|---|---|
| Person A | _name_ | _date tested_ | On call every other week, second in between |
| Person B | _name_ | _date tested_ | The same, the other way round |
| DGX administrator | _name, contact_ | not paged | Resets, reboots, cooling, other users' jobs |

- **Week:** changes on Monday at 10:00 IST, with the [handover](#handover).
- **Hours:** pages from 08:00 to 23:00 IST. Outside them nobody promises to answer. Two people cannot cover every night, and saying so is better than a promise that fails.
- **Second person:** is paged 5 minutes after an unacknowledged page.
- **Away:** swap before you leave, and write the swap in the table. Exams and holidays count.
- **Too much:** more than two pages in a night or five in a week means that an alert or the system needs fixing before anything new is built.
- **Where phones are set:** each person has a channel in `configs/notify.yaml`, and the turns are in [`configs/oncall.yaml`](../configs/oncall.example.yaml). The notifier follows them by itself: it pages who is on call, after 5 minutes the second person, after 15 everyone, and then every 15 minutes until somebody acknowledges. `GET /oncall` says whose turn it is.
- **Swap:** write it under `swaps` in that file. It counts at once. A file with a mistake is refused, and the last good one stays in force.
- **Is it too much?** `python -m incidents.report --config configs/notify.yaml` [counts](incident_lifecycle.md#reports) the pages for each person and marks a week over the limit.

| Week from | On call | Second | Swap |
|---|---|---|---|
| 28 December 2026 | _A_ | _B_ | |
| 4 January 2027 | _B_ | _A_ | |
| 11 January 2027 | _A_ | _B_ | |
| 18 January 2027 | _B_ | _A_ | |

### Who owns which alerts

The owner keeps the rule and its runbook right. That is not the same as being on call.

| Alerts | Owner |
|---|---|
| Gateway and tenants | _name_ |
| vLLM, KV cache, queue and SLO targets | _name_ |
| GPU and host | _name_ |
| Monitoring, notifier and heartbeat | _name_ |

## Severity

| Level | Means | Example | Response |
|---|---|---|---|
| SEV1 | No tenant can get completions | `GatewayDown`, or every vLLM replica is down | Now. Both people. |
| SEV2 | At least one tenant misses its SLO or gets errors | `GatewayServerErrors`, `GatewayTTFTSlow`, `GatewayTTFTBurn`, `GatewayStalled` | Within 15 minutes |
| SEV3 | Capacity or safety margin lost, users not affected | `GatewayReplicaDown`, a disk filling, audit records dropped | Same working day |
| SEV4 | Cosmetic or for information | A dashboard panel is empty | When convenient |

[All alerts](alerts.md) labelled `page` start as SEV2 and `ticket` as SEV3. Change the level when the facts do.

## When you are paged

1. **Acknowledge** within 5 minutes: `POST /incidents/{id}/ack` on the notifier, with your own [key](incident_lifecycle.md#who-may-call-the-api). After that a page escalates to the [second person](paging.md#2-a-second-person). Tickets do not.
2. **Open the runbook** linked in the message.
3. **Stop the harm first.** [Limit a tenant](runbooks/LimitATenant.md), route around a replica or undo the last change. Find the cause later.
4. **Say what you know** every 30 minutes for SEV1 and SEV2, even if nothing changed.
5. **Resolve with facts**: what you saw and what you did. The notifier writes the timeline into a postmortem draft.

Run a proposed capacity or limit change through F2 first if you have time. In its [backtest](evidence/f2_backtest.md) on unseen B200 shapes it missed no breach but raised many false alarms, so take a warning seriously and do not treat a PASS as a guarantee.

**On a shared GPU host, stop only processes that you started.** Ask the owner for anything else.

## Handover

Open incidents and who owns each · silences and when they expire · changes in the last week and the next one · anything that paged twice.

## After a SEV1 or SEV2

Write the postmortem within three working days, from the draft. Blame no one. Include the timeline, the effect on each tenant's SLO, what made it worse, and actions with an owner and a date. A person writes the conclusion.

## SLOs

TTFT and inter-token targets for each tenant are in [`configs/slos.yaml`](../configs/slos.yaml), and the burn-rate rules are generated from them. The inter-token targets are [provisional](itl_slo_rationale.md). The availability target is 99.5% of requests served without a 5xx, for every tenant. It is a proposal, set in [`render_rules.py`](../monitoring/render_rules.py). The Fleet dashboard shows how much of each error budget is left over the last 7 days, which is as long as metrics are kept. Review all of them each quarter, or when the model or GPU changes. No one owns them yet.
