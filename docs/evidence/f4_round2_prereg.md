# F4, second round: preregistration

Written 26 December 2026, before this run and before `forecast.trouble` or the worst case had a result. The [J3 result](../f4_v5.md#j3-result-26-december-2026) was known, and it led to v6. Predictions are SIMULATED, collected values will be MEASURED. Scored once. **First-round verdicts stay as they are and are shown beside this one.**

**Question:** the live rule looks back 25 s where it should look back 30 s, because real readings come a few milliseconds late. Does the repaired rule, [v6](../f4_v5.md#v6-the-repair), warn earlier on real vLLM without more false alarms, and is it good enough?

## The run

39 new episodes of 300 s in a fixed random order, about **210 minutes**, on Qwen3-32B-FP8 with `max_num_seqs=2048`. They are fixed in [f4_round2_episodes.json.gz](../f4_round2_episodes.json.gz).

| Kind | Episodes | What happens |
|---|---:|---|
| rise | 14 | chats, and a random second kind of request whose rate grows evenly from 0 |
| rise that ends | 4 | the same, but it stops after 150 to 210 s with the cache 50% to 90% full |
| stall | 8 | a steady load. The engine is paused with SIGSTOP for 20 to 90 s at a random moment |
| calm | 2 | a steady load that stays under half of the cache |
| public breach | 8 | BurstGPT traffic, FIT days, 6 times faster than recorded, with a breach and a full cache in the simulation |
| public near miss | 3 | the same traffic, cache 50% to 90% full, no breach |

No episode of the first round is used again, and no public episode shares a minute with J3. The sealed part of BurstGPT stays sealed. The episodes were chosen by what the simulated server does, never by a warning. They were not changed after the predictions below.

The rules decide on the recorded readings only and change nothing at the server, so one run judges all three. Stops and `--resume` follow the rules of [the first round](f4_trouble_prereg.md#the-run).

## Pass marks

A warning is in time if it comes 30 to 120 s before the target breaks. It is false if within 120 s neither the target breaks nor the cache is 95% full. Breaches count in rises and public breaches, if the cache was full.

| Answer | PASS needs |
|---|---|
| **v6 is better than the live rule** | at least as many breaches warned about in time as v3, a mean warning more than 1 s longer (no warning counts as 0 s), and no more false warnings |
| **v6 is good enough** | at least 75% of the breaches warned about in time, at least 65% of all warnings right, and none in the calm episodes |

Fewer than 12 breaches with a full cache: NO VERDICT for both. **INVALID** as in the first round: more than 1% of requests fail, a request or an episode is missing, a first token comes during a stall, or somebody else used the GPU.

v6 goes live only if both pass. If the first fails, v3 stays.

## Predictions

With readings 0.5 to 10 ms late, `python -m forecast.round2 --plan`:

| Server | Rule | Warned in time | Mean / median warning | False warnings | Of those after a stall | Warnings right | v6 better | v6 good enough |
|---|---|---:|---:|---:|---:|---:|---|---|
| as fitted | v3 | 19 of 22 | 44 / 40 s | 9 | 2 | 76% |  |  |
| as fitted | v5 | 19 of 22 | 43 / 40 s | 8 | 1 | 76% |  |  |
| as fitted | v6 | 20 of 22 | 47 / 45 s | 8 | 1 | 76% | PASS | PASS |
| 20% slower | v3 | 10 of 20 | 33 / 32 s | 4 | 2 | 89% |  |  |
| 20% slower | v5 | 10 of 20 | 33 / 32 s | 5 | 2 | 86% |  |  |
| 20% slower | v6 | 10 of 20 | 36 / 32 s | 5 | 1 | 86% | FAIL | FAIL |
| 15% faster | v3 | 16 of 17 | 40 / 40 s | 4 | 0 | 85% |  |  |
| 15% faster | v5 | 16 of 17 | 40 / 40 s | 4 | 0 | 84% |  |  |
| 15% faster | v6 | 16 of 17 | 41 / 40 s | 6 | 0 | 78% | FAIL | PASS |
| 10% less cache | v3 | 21 of 22 | 44 / 40 s | 7 | 1 | 81% |  |  |
| 10% less cache | v5 | 21 of 22 | 43 / 40 s | 6 | 0 | 83% |  |  |
| 10% less cache | v6 | 21 of 22 | 46 / 40 s | 6 | 0 | 83% | PASS | PASS |

**I expect PASS for both on a server as fitted, and the first one is not safe.** On two of four simulated servers one or two extra false warnings make it fail. The gain is small: about 3 s more warning on average. "Good enough" fails on a server 20% slower, where the queue builds up before the cache is full.

This is far from perfect, and no result here can make it perfect. A burst of prompts cannot be foreseen at all.

## Run it

```bash
python3 -m forecast.round2 --base URL --model NAME --pid PID --vllm-log FILE --out DIR
python3 -m forecast.round2 --score DIR      # afterwards, once
```

For `configs/holiday_tests.txt`: `f4-round2|2048|210|python3 -m forecast.round2`
