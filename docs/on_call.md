# On-call guide

For two people running one service. First [make a page reach your phone](paging.md). Names and times are proposals until the team agrees on them.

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
3. **Stop the harm first.** Lower a cap, route around a replica or undo the last change. Find the cause later.
4. **Say what you know** every 30 minutes for SEV1 and SEV2, even if nothing changed.
5. **Resolve with facts**: what you saw and what you did. The notifier writes the timeline into a postmortem draft.

Run a proposed capacity or limit change through F2 first if you have time. In its [backtest](evidence/f2_backtest.md) on unseen B200 shapes it missed no breach but raised many false alarms, so take a warning seriously and do not treat a PASS as a guarantee.

**On a shared GPU host, stop only processes that you started.** Ask the owner for anything else.

## Handover

Open incidents and who owns each · silences and when they expire · changes in the last week and the next one · anything that paged twice.

## After a SEV1 or SEV2

Write the postmortem within three working days, from the draft. Blame no one. Include the timeline, the effect on each tenant's SLO, what made it worse, and actions with an owner and a date. A person writes the conclusion.

## SLOs

TTFT and inter-token targets for each tenant are in [`configs/slos.yaml`](../configs/slos.yaml), and the burn-rate rules are generated from them. The inter-token targets are [provisional](itl_slo_rationale.md). Review all of them each quarter, or when the model or GPU changes. No one owns them yet.
