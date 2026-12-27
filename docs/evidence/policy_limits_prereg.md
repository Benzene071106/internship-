# In-flight limits and the fair queue (2.14, 2.15): plan

Written on 25 December 2026, before either test below has run. [The first plan](policy_mix_prereg.md) covers only shutting a team out completely. This one covers limits in between, and the fair queue. The simulation is `twinloop/policy_sim.py`, unchanged.

## Two tests

| Run | GPU test | What it adds |
|---|---|---|
| `fair-queue` | [the Gateway's own test](../fair_queue_gpu.md), already on the holiday list and unchanged | a second reading of its data, no extra GPU time |
| `limits` | `stress/limits_gpu.py`, new, about 30 minutes, 512 slots | the only fresh measurement of limits between 0 and "none" |

In the limits test a quiet team sends 5 chats per second (286 tokens in, 128 out) for 20 s. A heavy team sends one of these at the same time:

| Heavy team | Per second | Prompt | Output |
|---|---:|---:|---:|
| many chats | 100 | 286 | 128 |
| long prompts | 10 | 3030 | 64 |
| long answers | 40 | 46 | 600 |

Each runs with no limit, with a limit of 16, 64 and 128 requests for the heavy team, and with 64 together with the fair queue. Three repeats, 45 trials. Rejected requests are not sent again.

## Predictions

Made from the planned loads alone and frozen in [policy_mix_fair_queue.json](policy_mix_fair_queue.json) and [policy_mix_limits.json](policy_mix_limits.json). Each number is the median of 21 replays whose arrivals differ by up to 4 ms.

## Pass marks

A measurement is the median of the repeats. Each run is scored once and has its own verdict. PASS needs all of its marks.

**Both runs.** TTFT p95 of both teams, where the prediction or the measurement is at least 0.5 s: median error at most 30%, and at least 80% within 0.76 to 1.769 times the prediction. For the heavy team only served requests count.

**Fair queue.**

- For five of the six pairs of burst and queue size the simulation says correctly whether the queue at least halves the quiet team's p95. All five must be right. It says yes for many chats and long prompts with both sizes, and no for long answers with 24576.
- The sixth, long answers with 16384, is only reported, see below.
- Time until all is done: median error at most 30%.

**Limits.**

- Served share of the heavy team: median error at most 5 points, worst at most 10 points.
- For each of the three loads, the loosest limit that keeps the quiet team's p95 within 3 s in the simulation also keeps it on the GPU. If the simulation finds none, there must be none.

Nothing is scored if a request fails or a trial is missing. Neither the simulation nor its constants are changed after a result is read.

```
python -m stress.limits_gpu --base URL --model NAME --pid PID --vllm-log FILE --out DIR
python scripts/policy_limits_check.py score fair-queue ~/sweeps/holiday-fair-queue
python scripts/policy_limits_check.py score limits DIR
```

## Rehearsal

20 simulated servers whose speed differs from ours in every constant. MODELED: they share the scheduler with the prediction, so the real result is likely worse.

| Run | up to 15% | up to 30% |
|---|---|---|
| fair queue | 18 PASS, 2 FAIL | 15 PASS, 5 FAIL |
| limits | 16 PASS, 4 FAIL | 14 PASS, 6 FAIL |

**A weak spot of the fair queue, found here.** The queue holds prompts back, not running answers. 700 long answers can fill all 512 slots within two seconds, and then a chat waits until one ends, about 35 s. On our own constants the queue at 16384 just avoids that. It helped on only 3 of 20 servers that differed by up to 15%. **The Gateway's own test will therefore probably fail its mark for long answers.** In the simulation a limit for the heavy team below the number of slots closes the gap: with 448 or less beside the queue, the quiet team's p95 stayed under 3 s on 12 of 12 servers.

The first version of the fair-queue mark asked which of three settings is best. It failed on 13 of 20 rehearsal servers. It was replaced before any measurement, together with the exclusion of the weak spot.

## Limits of this plan

- One GPU, one model, 512 slots, evenly spaced arrivals, two teams.
- Per-minute and daily token limits are not simulated, and neither are clients that retry after a 429.
- 15 and 12 settings are few. A PASS means "right in these cases", not an accuracy.
- A PASS changes no verdict in the product by itself. `PASS (provisional)` stays until a person decides.
