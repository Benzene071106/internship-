# A 15-minute walkthrough

For someone who runs services for a living. Say what is real and what is a mock before they ask.

**Start 15 minutes early**, so that the graphs have history:

```bash
docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml --profile traffic up --build -d
docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml logs console | grep "Console key"
```

Open these tabs: [Grafana](http://127.0.0.1:13000/), [incidents](http://127.0.0.1:18010/incidents), and the [Console](http://localhost:13001/login) with the key from the log.

## 1. The problem (1 min)

Several teams share one GPU server. One of them sends a flood, everyone gets slow, and nobody can say who caused it or what would have prevented it. vLLM does not know about teams.

**Say it now:** "This laptop runs a mock instead of a GPU. The gateway, the alerts and the incident service are the real ones. I will point out the numbers that come from a real B200."

## 2. From a slow graph to one request (3 min)

On the Fleet dashboard, find the tenant whose first-token time goes above its target. The mock slows it down for two minutes in every ten. Click a dot on the latency graph to open that request's trace, then its log line. The log has the tenant, the token counts and the timings, and no prompt text.

[Tracing](tracing.md) · [Dashboard guide](dashboard_guide.md)

## 3. Break it (4 min)

```bash
docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml pause demo
```

While you wait about a minute and a half for `GatewayDown`, open [the alert catalogue](alerts.md) and one runbook. Then reload the incidents tab and show the page, its runbook link and its timeline. Bring the service back, and the incident resolves by itself:

```bash
docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml unpause demo
```

Then show the [fault scorecard](scorecard.md): how many injected faults the alerts caught, and how often they would have woken someone for nothing. It includes the first run and what it got wrong.

## 4. Stop one team from hurting the others (3 min)

Show the [B200 fairness runs](evidence/dgx_fairness_distinct.md). These numbers are **measured on the GPU**. With a cap on the flooding team, the other team's end-to-end p95 fell by 39.6% to 75.2%, depending on the size of the flood. The price is in the same table: the flooding team got only 8.0% to 2.7% of its requests served.

Then show [limits per minute and per day, and the cost report](tenant_quotas.md).

## 5. Ask before you change something (3 min)

In the Console, open What-if, propose a higher limit and read the verdict. Then be plain about how far to trust it:

- F1, the latency model under it, passed a preregistered test on request shapes it had not seen.
- F2, the verdict, does not yet separate safe from risky well enough. It raises many false alarms, and its second version failed a new test. Treat it as a warning, never as an approval.
- F4, early forecasting, did not work.

Nothing on the request path or the paging path depends on any of them. [Results](RESULTS.md#twin-features)

## Questions to expect

| Question | Answer |
|---|---|
| Is it in production? | No. No outside team has used it. The gateway has served real vLLM on the B200 only during experiments. |
| What happens if the Gateway dies? | Everything stops, and `GatewayDown` pages. There is one Gateway, because limits are counted in its memory. [What still assumes one](kubernetes.md#what-still-assumes-one) |
| Why not LiteLLM, Kong or Envoy? | For keys and limits alone, use one of those. This project adds the link from limits to measured latency on a given GPU. |
| Do you store prompts? | No. Logs hold token counts and timings. [Threat model](threat_model.md) |
| Has someone tried to break in? | Only we have. [Security tests](security_tests.md) |
| Does it work for another model or GPU? | The gateway and the alerts do. The twin needs a new sweep. |

## Ask them

1. Which of these alerts would you delete?
2. What would stop you from putting this in front of a real model?
3. Who should own the latency targets?
