# Fair queueing between teams

Off by default. To turn it on, add this to `gateway.yaml` and restart:

```yaml
fair_queue:
  max_pending_tokens: 24576     # three full vLLM steps; 16384 failed on the GPU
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

**No limit is best for every burst** without `slots`, see below. In this simulation 16384 is the only one tried that protects the quiet team in all three, but it doubles the bursting team's time with long prompts, because the server's steps are then no longer full. 24576 avoids that and fails to help against long answers, which fill the server's request slots before the queue forms.

## Keep request slots free (`slots`)

The queue above holds prompts back, not running answers. One team's long answers can still fill every request slot of the server, and then a chat waits until one of them ends. With `slots` the Gateway also counts running answers:

```yaml
fair_queue:
  max_pending_tokens: 24576
  slots: 512                  # vLLM's --max-num-seqs
```

A team may hold at most 7 times the slots that are still free: 448 of 512 if it is alone, 238 each if two teams want everything. So some always stay free for a team that comes later. A team with nothing at the server may always send one request. Without `slots` the queue works as before.

The simulation is `python scripts/fair_slots_sim.py`: the bursts and marks of the [GPU test](fair_queue_gpu.md) on 40 simulated servers whose constants differ from ours by up to 15%, and 40 with up to 30%. The numbers are servers on which both marks hold.

| Burst | 16384 | 24576 | 16384 and slots | 24576 and slots |
|---|---:|---:|---:|---:|
| many chats | 40, 40 | 40, 40 | 40, 40 | 40, 40 |
| long prompts | 38, 31 | 40, 40 | 38, 30 | 40, 40 |
| long answers | 15, 11 | 6, 0 | 40, 40 | 40, 40 |

SIMULATED, not run on a GPU. The test's own bursts were used to choose this version, so its result there is no blind proof.

## Limits

- `slots` protects request slots, not KV memory. Long prompts and answers of one team can still fill that.
- Without `slots` it failed its GPU test, with 16384: [cause and fix](evidence/fair_queue_cause.md). With `slots` it has not run on a GPU.
- Prompt size is estimated at four characters per token, so other scripts such as Hindi are undercounted. The simulation uses exact sizes.
- A team is the authenticated tenant. With `auth: "off"`, anyone can invent team names and get more turns.
- One queue per Gateway process, for all replicas together.
- F3 v4 replays requests in arrival order, so it does not describe a server behind this queue. Turn one of them off when testing the other.
