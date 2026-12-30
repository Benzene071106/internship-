# How the system fits together, and how it fails

The [README](../README.md) has the overview drawing. This page follows the data and says what users notice when a part dies.

## Two paths that do not wait for each other

```mermaid
flowchart TB
  subgraph hot [Hot path: seconds, must stay up]
    direction LR
    T[Teams] --> G[Gateway] --> V[vLLM]
    G & V --> P[Prometheus rules] --> A[Alertmanager] --> N[Notifier] --> O((On call))
  end
  subgraph slow [Analytical path: minutes, may be off]
    direction LR
    L[Request log] --> C[Cost and usage reports]
    S[GPU sweeps] --> M[Twin: F1 to F4] --> K[Console and CI advice]
  end
  G -.->|one JSON line per request| L
```

The Gateway, the rules and the notifier never call the twin, and a test checks that they do not import it. The Console does, so it can be slow or down without touching a request or a page. [Why](architecture_decisions.md#1-the-twin-is-advisory-and-never-on-the-request-path)

## One request

1. The Gateway checks the key or token. It gives the tenant, whatever the client claims in `X-Group`.
2. It checks the tenant's requests in flight, requests and tokens per minute, and tokens per day. Over a limit, the answer is a 429 with `Retry-After`, and vLLM never sees the request.
3. It picks the replica with the fewest requests in flight and streams the answer back.
4. It writes one line to the request log and updates its metrics. With tracing on, it also sends a trace. All three hold sizes and timings. Prompt text is stored nowhere.

## One alert

1. Prometheus reads every part's metrics every few seconds and evaluates [the rules](alerts.md).
2. Alertmanager groups what fires, and holds back an alert that another one explains.
3. The notifier opens one incident, stores it in SQLite, and sends the message. It calls the next person on the [schedule](on_call.md) if nobody acknowledges a page.
4. If there is a [repair](remediation.md) for it, the message asks for an approval. A separate program, the runner, carries it out. The notifier runs no commands.

## What happens when a part dies

"Checked" says how we know. Everything was checked on mocks, and none of it on the DGX.

| Part that dies | Users notice | Who is told | Checked |
|---|---|---|---|
| The only Gateway | Everything stops, and running answers are cut off. | `GatewayDown` pages after about a minute and a half | [Scorecard](scorecard.md) |
| One vLLM replica of several | Its running answers fail. New requests go to the others. | `GatewayReplicaDown`, a ticket | Scorecard and [Kubernetes test](kubernetes.md) |
| One Gateway of two | Its running answers are cut off. New requests go to the other. | `ScrapeTargetDown`, a ticket after 5 minutes | [Drill](high_availability.md) |
| The database that Gateways share | Nothing. Each Gateway enforces its share of the limits. | `GatewayLimitsNotShared`, a ticket | [Drill](high_availability.md) |
| Every vLLM replica | Every request gets a 502 | `GatewayServerErrors` pages | Scorecard |
| vLLM hangs | Requests wait, for up to 10 minutes | `VLLMStalled` or `GatewayStalled` pages. With no traffic, `SyntheticProbeFailing` does. | Scorecard |
| The disk of the request log fills | Nothing. Lost lines are missing from cost and usage. | `GatewayRequestLogFailing`, a ticket | Test |
| Login service (OIDC) | Tokens work while their signing key is still known. API keys always work. | Nobody | Test |
| Trace store (Jaeger) | Nothing. New traces are lost. | `ScrapeTargetDown` only if you scrape it | By hand: 300 of 300 requests served |
| Log store (Loki, Alloy) | Nothing. The Gateway writes a file and does not know them. | As above | From the design |
| Prometheus | Nothing | With [two](high_availability.md): the other one, a ticket. With one: **nobody**, unless the outside [heartbeat](paging.md#3-an-alarm-for-when-the-monitoring-dies) is set up. It has not been proven yet. | From the design |
| Alertmanager | Nothing | As for Prometheus, and the other one sends the message | From the design |
| Notifier | Nothing | Nobody while it is down. `ScrapeTargetDown` needs the notifier too. Alertmanager tries again, so the page comes late. | By hand: open 42 s after the notifier came back |
| Slack, Jira or a phone service | Nothing | The other channels. `NotifierPageUndelivered` after 3 minutes. The message is tried again until it arrives. | [Drill](evidence/incident_drill.md) |
| Runner | Nothing | Nobody until a repair is approved; then it is reported as lost | Test |
| Notifier's disk | Nothing | `IncidentStoreFailing`, a ticket. Alerts still go out from memory. | Test |
| Console, twin | Nothing. You lose advice and one screen. | Nobody | Test that nothing else imports the twin |
| The whole host | Everything stops | **Nobody**, unless the outside heartbeat is set up. For the DGX, `DGXHostDown` in Grafana Cloud pages too. | From the design |

## The weakest points

1. **One Gateway, unless you set up two.** Two need a [shared database](high_availability.md). The DGX and the Compose files run one. [What still assumes one](kubernetes.md#what-still-assumes-one)
2. **The monitoring shares a host with what it watches.** Only something outside can report that the host is gone, so set up the heartbeat first.
3. **A restart of the Gateway ends what is running.** Running answers are cut off, unless `drain_s` is set. Today's token budgets are read back from the request log.
