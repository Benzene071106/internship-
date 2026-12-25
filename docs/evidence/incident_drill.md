# Incident drill: a storm of alerts, crashes, and a repair

**Simulated.** Slack and Jira are stand-ins, vLLM is a mock, and everything ran on one machine. Nothing here was sent to a real person, and no phone rang. Run on 25 December 2026 with `python -m stress.incident_drill`; the figures are in [`incident_drill.json`](incident_drill.json).

| Part | What went wrong on purpose | Result |
|---|---|---|
| `storm-one` | 120 alerts (60 pages), one notifier, killed 3 times. Slack and Jira were each away twice for 7 to 10 s, and 1 phone message in 10 failed. | 0 pages lost, 0 rang twice, 0 double Jira issues |
| `storm-pair` | The same alerts, two notifiers with PostgreSQL. The active one was killed twice, and the database was away for 4 s. | 0 lost, 0 rang twice, 0 double Jira issues |
| `repair` | A flood, advice from the twin, approval, limit, and then a change that breaks the Gateway | See below |

In `repair`, one team flooded the mock server. The other team's slowest 5% waited 10.8 s for a first token. The twin proposed a limit of 23 requests at a time and expected 0.5 to 1.8 s. The one who proposed it and the runner were both refused as approvers. A second person approved, the runner applied it, and the same flood then gave 0.57 s. The price: 382 of the flooding team's 640 requests got a 429. The change that broke the Gateway did not pass its check and was undone.

The mock is simulated by the same kind of model as the twin, so the good match says little about a GPU.

**Does the drill notice a fault?** With the notifier's retry switched off, it fails. Before two repairs that it led to, 14 of 60 pages rang twice after a crash (8 with two notifiers), and an alert could be lost if the notifier died just after accepting it.
