# Soak with a fake model: plan and pass marks

Written on 28 December 2026, before the first run. The marks are constants in `stress/incident_soak.py` and are not changed after a result is read.

**This is not the 24-hour run.** It lasts about 5 hours on a machine of GitHub Actions, because a job there may take 6 at most. The model is a fake that needs no GPU. It shows whether our alerting and incident tools stay right for hours while things keep breaking. It says nothing about the DGX.

## The test

Three stacks run side by side. Each has two fake vLLM servers, the real Gateway, Prometheus with the production rules unchanged, Alertmanager with the production routing, and the real notifier, which writes messages to a file and tickets to a stand-in for Jira. Two teams send one request per second each.

Each stack goes through its eight events three times, with 6 minutes to recover after each, and then 15 quiet minutes. In all that is 36 faults that must page, 6 that must open a ticket, and 33 harmless events that must stay quiet.

| Stack | Must page | Must open a ticket, no page | Must not page |
|---|---|---|---|
| 1, Gateway never stopped | hang, 30% errors, all servers down, slow first token | | quiet, triple traffic, clients that give up, one-minute burst |
| 2 | Gateway crash, Gateway crash loop, vLLM crash loop, critical GPU error | | invalid requests, rolling restart, tenant over its cap, no traffic |
| 3 | memory error, one server hangs, hang without traffic, cache climbs | GPU data frozen, cache in the wrong unit | harmless GPU message, one server restarts for 90 s |

All these events have passed one by one before ([fault scorecard](../scorecard.md)). New is that each comes back again and again in the same stack, for hours, with the notifier never restarted.

## Pass marks

| Question | Mark |
|---|---|
| Missed incidents | **None** of the 36 pages and 6 tickets |
| False pages | **None**, in a harmless event, in a ticket event, or outside all events. A page up to 3 minutes after the end of a fault belongs to it. |
| Pages per fault | At most 1.5 on average |
| Pages still open after the last 15 quiet minutes | None |
| Jira | Exactly one ticket for each incident, closed if and only if the incident is over |
| Memory of the three notifiers, and of the Gateway in stack 1 | At most 2 MiB per hour, from the second time through the events to the third, so that the load is the same |

PASS needs all of them. A run whose traffic is not healthy in the first 5 minutes is INVALID. If a run fails, it stays on record and a repaired one is a second run.

Only reported: seconds until each page, tickets beside a page, and the memory of the Gateways that are killed as part of the test.

```
python -m stress.incident_soak --out out/soak
```

## Start

`.github/workflows/incident_soak.yml` starts it when a push changes `docs/evidence/incident_soak_runs.md`. That file lists the runs.
