# Fair queueing between teams

Off by default. To turn it on, add this to `gateway.yaml` and restart:

```yaml
fair_queue:
  max_pending_tokens: 16384     # about two full vLLM steps
  weights: {interactive: 2}     # optional; every other team has weight 1
```

vLLM reads prompts in order of arrival, so one team's burst makes everyone wait. With this setting, at most `max_pending_tokens` prompt tokens are at vLLM without a first token. Other requests wait in the Gateway, one line per team, and the team that has had the least service for its weight goes next. The prompt counts `messages`, `tools` and `documents`. Set `default_max_tokens` as well: a chat without a cap otherwise counts as 1 output token. Service is the prompt plus the largest output the request may produce, over all its parallel completions. Nothing is rejected or dropped. A request that waits longer than `timeout_s` gets a 504.

The metric `gateway_fair_queue_waiting` shows who is waiting, and the request log gets `queued_s`. TTFT includes the wait.

## What it should do (SIMULATED, not measured)

A quiet team sends 20 short chats per second for 2 s while another team bursts. `python scripts/fair_queue_sim.py` lets the real queue code decide when each request reaches the [simulated](../enginesim/core.py) B200 server. TTFT p95 in seconds, quiet team / bursting team:

| Burst | Off | 32768 | 24576 | 16384 | 8192 |
|---|---:|---:|---:|---:|---:|
| 600 ordinary chats | 15.0 / 15.4 | 2.1 / 15.4 | 1.6 / 15.4 | 1.2 / 15.3 | 3.1 / 34.5 |
| 60 long prompts | 8.5 / 8.9 | 1.9 / 8.9 | 1.6 / 9.0 | 2.8 / 18.4 | 2.5 / 26.3 |
| 700 long answers | 37.8 / 37.8 | 37.8 / 37.8 | 35.9 / 37.2 | 2.3 / 37.7 | 1.4 / 35.8 |

**No limit is best for every burst.** 16384 is the only one tried that protects the quiet team in all three, but it doubles the bursting team's time with long prompts, because the server's steps are then no longer full. 24576 avoids that and fails to help against long answers, which fill the server's request slots before the queue forms.

## Limits

- Not tested on a GPU. Measure it before turning it on: [plan and pass marks](fair_queue_gpu.md).
- Prompt size is estimated at four characters per token, so other scripts such as Hindi are undercounted. The simulation uses exact sizes.
- A team is the authenticated tenant. With `auth: "off"`, anyone can invent team names and get more turns.
- One queue per Gateway process, for all replicas together.
- F3 v4 replays requests in arrival order, so it does not describe a server behind this queue. Turn one of them off when testing the other.
