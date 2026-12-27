# A 15-minute walkthrough

For someone who runs services for a living. It runs on a laptop with Docker and needs no GPU. Say what is real and what is a mock before they ask.

## Before they arrive

**Start 15 minutes early.** The mock slows one tenant down for the first two minutes of every ten, so the graph then has a slow spell to show. Allow longer the first time, for the images to download.

```bash
docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml --profile traffic up --build -d
docker compose -p ops-preflight-demo logs console
```

The second command prints the Console key. Every restart makes a new key. Open three tabs:

1. [Fleet dashboard, last 30 minutes](http://127.0.0.1:13000/d/ops-fleet?from=now-30m&to=now). The default view is 24 hours, which hides a fresh demo in one corner.
2. [Incidents](http://127.0.0.1:18010/incidents). This is plain JSON, so turn on the browser's pretty print.
3. [Console](http://localhost:13001/login), signed in with the key.

**Click through steps 2 and 3 once yourself.** Keep a screenshot of each, in case Docker fails in front of them.

## 1. The problem (1 min)

Several teams share one GPU server. One of them sends a flood, everyone gets slow, and nobody can say who caused it or what would have prevented it. vLLM does not know about teams.

**Say it now:** "This laptop runs a mock instead of a GPU. The gateway, the alerts and the incident service are the real ones. I will point out the numbers that come from a real B200."

## 2. From a slow graph to one request (3 min)

1. On the Fleet dashboard, go to **TTFT p95 by group**. The line above its dashed target is `ChatGPT-Conversation log`.
2. Point at a high dot in its **newest** slow spell and click **Open trace**. A new tab shows where that request spent its time. Traces are kept for about 20 minutes, so an old dot opens an empty page.
3. Click **Related logs**. The log line of the same request opens beside the trace.

**Say:** "From a slow graph to the exact request in two clicks. The log has the team, the token counts and the timings. It has no prompt text."

[Tracing](tracing.md) · [Dashboard guide](dashboard_guide.md)

## 3. Break it (4 min)

```bash
docker compose -p ops-preflight-demo pause demo
```

The page arrives after about a minute and a half. While you wait, open [the alert catalogue](alerts.md) and [the runbook for this alert](runbooks/GatewayDown.md). Then reload the incidents tab and find `GatewayDown`, with its summary, runbook link and timeline. A `GatewayTTFT` incident beside it is the slow tenant from step 2.

Bring the service back. The incident resolves by itself in a little over a minute:

```bash
docker compose -p ops-preflight-demo unpause demo
```

**Say:** "Alerts are easy to write and hard to trust, so we injected faults and counted." Show the [fault scorecard](scorecard.md). The first run failed: two of seven faults never paged, and one page was false. The rules were changed after that.

## 4. Stop one team from hurting the others (3 min)

Show the [B200 fairness runs](evidence/dgx_fairness_distinct.md). These numbers are **measured on the GPU**. With a cap on the flooding team, the other team's end-to-end p95 fell by 39.6% to 75.2%, depending on the size of the flood. The price is in the same table: the flooding team got only 8.0% to 2.7% of its requests served.

Then show [limits per minute and per day, and the cost report](tenant_quotas.md).

## 5. Ask before you change something (3 min)

In the Console, go to **Causal twin**, then **What if?** Pick `ChatGPT-API log` and move the slider:

| Concurrency | Verdict | Say |
|---:|---|---|
| 64 | RISKY | "The estimate is 2.4 s, under the 3 s target. The upper bound is 5 s, so it warns." |
| 16 | UNKNOWN | "Even here it does not say PASS. The model has not earned that yet." |

Then show the score so far. Each test on the DGX was written down before it ran and was scored once:

| Part | What it does | DGX tests passed |
|---|---|---|
| F1 | Predicts latency for a given load | 2 of 2 |
| F2 | Says whether a change is safe | 0 of 2 |
| F3 | Names the team that caused the slowness | 1 of 3 |
| F4 | Warns before a target is missed | None. It did no better than chance on recorded traffic. |

**Say:** "There are newer versions of all four. None has a DGX result yet, and the new F4 has already failed its blind tests on simulated traffic. Nothing that serves a request or pages a person depends on them." [Results](RESULTS.md#twin-features)

The F3 card on this page is one recorded DGX trial, not live data.

## Questions to expect

| Question | Answer |
|---|---|
| Is it in production? | No. No outside team has used it. The gateway has served real vLLM on the B200 only during experiments. |
| So what did you prove on a real GPU? | Two things: a cap protects the other team, and F1 predicts first-token time within its error limit. Both on one GPU, one model and one vLLM setup. |
| If F2 fails, why show it? | It missed no real breach in the backtest, but it raised 25 false alarms and approved nothing. It is a warning, never an approval. |
| Is one GPU enough to trust F1? | Not for another GPU or model. Its median error was 15.4% and 21.2% in the two tests, and single cells were much worse. |
| What happens if the Gateway dies? | Everything stops, and `GatewayDown` pages. There is one Gateway, because limits are counted in its memory. [What still assumes one](kubernetes.md#what-still-assumes-one) |
| Who gets the page at 3 a.m.? | Nobody yet. The rota is a draft without names. [On call](on_call.md) |
| Why not LiteLLM, Kong or Envoy? | For keys and limits alone, use one of those. This project adds the link from limits to measured latency on a given GPU. |
| Do you store prompts? | No. Logs hold token counts and timings. [Threat model](threat_model.md) |
| Has someone tried to break in? | Only we have. [Security tests](security_tests.md) |
| What about your dependencies? | Images and packages are pinned by hash, and CI scans them. Two known issues are accepted until 15 March 2027. [Supply chain](supply_chain.md) |
| Does it work for another model or GPU? | The gateway and the alerts do. The twin needs a new sweep. |

If you do not know an answer, say so and write the question down.

## Ask them

1. Which of these alerts would you delete?
2. What would stop you from putting this in front of a real model?
3. Who should own the latency targets?

## Afterwards

```bash
docker compose -p ops-preflight-demo --profile traffic down
```
