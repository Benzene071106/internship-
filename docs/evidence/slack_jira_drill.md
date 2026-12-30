# Real Slack and Jira: the drill passed

On 28 December 2026 Tiwari ran `python -m scripts.connect_drill` ([steps](../connect_slack_jira.md)) on their own laptop, against a real Slack workspace and a real Jira Cloud site.

| Check | Result |
|---|---|
| Last line of the drill | `DRILL: PASS` |
| Slack channel | Got `INCIDENT OPEN`, then `RESOLVED` (seen by Tiwari) |
| Jira | Exactly one ticket, closed as Done, with a comment on the resolution |
| Secrets | Three files on the laptop only. None went into a chat, this repository or the DGX. The Jira token expires on 27 January 2027. |

The names of the workspace, the channel and the Jira site are left out on purpose, because this repository is public.

**What it shows:** Slack and Jira take what the notifier sends: a message, a ticket, and closing that ticket.
**What it does not show:** that a real alert from the DGX gets there. It was a drill incident, started by hand, and nothing on the DGX is connected to Slack or Jira.
