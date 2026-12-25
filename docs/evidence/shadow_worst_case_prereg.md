# Shadow mode on the worst-case test (2.40): plan

Written on 24 December 2026, before the worst-case test of 27 December (`stress/worst_case.py`, PR 213). No new GPU work and no extra process beside that test: its Gateway log is replayed afterwards. It is the only planned run whose traffic fits shadow mode, because every request length is inside the measured region.

## What is judged

Windows of 150 s, one pair per team with at least 100 requests:

- from the start of `quiet` to the pause of vLLM, without the last window, whose requests the pause delayed;
- from the end of `crash-in-overload` to the end of the test.

Windows in which the log shows more than 80% of the KV cache in demand are listed, not judged. That is the product's rule.

## Pass marks

PASS needs all three, by the thresholds in [`configs/twin_lifecycle.yaml`](../../configs/twin_lifecycle.yaml):

1. The reviewed model, with the KV cache size that vLLM reported, ends as `OK`.
2. The same model with every step made 0.6 times as long ends as `DRIFT`.
3. The same with 1.5 times ends as `DRIFT`.

INCONCLUSIVE if any of the three has fewer than 10 judged pairs. FAIL otherwise. Scored once, after the worst-case test itself:

```
python scripts/shadow_worst_case.py --score DIR
```

## Rehearsal

20 simulated servers whose speed differs from the model in every constant. MODELED: they share the scheduler with the model.

| Difference | Verdicts | Pairs judged / not judged |
|---|---|---|
| up to 15% | 20 PASS | 18 / 14 |
| up to 30% | 19 PASS, 1 FAIL | 18 / 14 |

**The first rehearsal found a real fault.** Shadow mode then judged overloaded windows too, and called a good model drifted on 9 of 20 servers that differed by at most 15%. Clients that wait for an answer slow down together with the server, so replaying their arrivals on a slightly different model builds or drains the queue at the wrong time. Since then nearly full windows are not judged. The load is read from the log, so that a wrong model cannot excuse itself.

## Limits

- A replay after the run, not a watcher beside it. It shows that the method works on a live server's log, not that the schedule and the alarm work.
- One night, one server. The server is not really made slower: drift is simulated by making the model wrong.
- Drift that shows only under overload stays invisible.
- If the Gateway attack runs beside the test, its own Gateway log is read as well. Requests that failed or were cut off are in no log line that counts, so a load made of those is not seen.
