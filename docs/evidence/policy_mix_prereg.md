# Several teams on one server (2.14, 2.15): plan for a second reading of the F3 tests

Written on 24 December 2026, before [J6](f3_v4_prereg.md) and the second F3 test (`docs/evidence/f3_second_prereg.md`, PR 212) have run. No new GPU work: those two tests measure one team, AIML, together with every subset of the other teams. That is also a test of `twinloop/policy_sim.py`, whose server constants were never checked on a mix of teams in a test planned beforehand.

## What is predicted

The TTFT p95 of every team in every mix, from the planned loads alone. A team that is left out has a limit of 0 in the policy. The predictions are frozen in [policy_mix_j6.json](policy_mix_j6.json) and [policy_mix_f3_second.json](policy_mix_f3_second.json), the second one from PR 212 at `07198cf`. Each is the median of 21 replays whose arrivals differ by up to 4 ms, because a few milliseconds decide which prompts share a step. Pause cases are left out: traffic cannot predict them.

**Fixed size of the KV cache.** The predictions assume 477,504 tokens and 512 slots, as F3's plan does. The size in the run may differ, and nothing is recomputed: the frozen numbers are scored. It hardly matters. With 400,000 to 700,000 tokens no prediction changes by more than 5%; with 300,000 it is 2 of 192 (J6) and 3 of 420 (second test). Below 300,000 the size is named next to the verdict as a possible cause.

**Times.** J6 has the times that the clients saw, for every team. The second test is scored on the Gateway's own log, also for AIML.

## Pass marks

Each run is scored once and has its own verdicts. A measurement is the median of the three repeats.

**2.14, the size of the wait.** For every team with at least 20 requests in a mix. PASS needs all of these:

- The median error is at most 30%, and at least 80% of the measurements are within 0.76 to 1.769 times the prediction. These are the marks of [shadow mode](../../configs/twin_lifecycle.yaml) and the F2 v4 margins for random arrivals. Values where both numbers are below 0.5 s are left out here.
- At a target of 3 s the range says yes, no, or too close to call. At least 95% of the clear answers are right, and more than by always giving the more common answer.
- At least half of the answers are clear.

**2.15, which team to limit.** For every case where AIML misses 3 s with everybody present, and where it matters by more than 10% which other team is taken away. The simulation names the team whose absence helps AIML most. An answer is right if AIML's measured p95 is then within 10% of the best option. PASS needs at least 90% right, and more right than limiting the team with the most requests, and than limiting the one with the most tokens. INCONCLUSIVE with fewer than 12 such cases.

## Order

1. F3 is scored first. The scorer stops if the file with F3's verdict does not exist. Nothing of F3 may be changed because of these results, and nothing here is tuned on the data.
2. If F3's run is invalid, incomplete, or has a failed request, nothing is scored here either.
3. If the second test's cases change before it runs, new predictions are published before its first measurement. The scorer refuses other request counts than the planned ones.

```
python scripts/policy_mix_check.py score j6 <run>/coalitions/f3_cases.jsonl --f3-verdict <F3's verdict file> --json-out FILE
python scripts/policy_mix_check.py score f3-second DIR/trials.jsonl --f3-verdict DIR/verdict.json --json-out FILE
```

## Rehearsal

20 simulated servers whose speed differs from ours in every constant. MODELED: the rehearsal shares its scheduler with the prediction, so the real result is likely worse.

| Run | Difference | 2.14 | 2.15 |
|---|---|---|---|
| J6 | up to 15% | 20 PASS | 20 PASS |
| J6 | up to 30% | 16 PASS, 4 FAIL | 20 PASS |
| Second test | up to 15% | 20 PASS | 18 PASS, 2 FAIL |
| Second test | up to 30% | 17 PASS, 3 FAIL | 15 PASS, 5 FAIL |

J6 has 14 to 16 cases for 2.15, close to the minimum of 12. The second test has 31 to 37.

## Limits

- **Not extra proof for F3, and F3 is none for this.** Both use the same simulator and the same measurements.
- "Limit" means taking a team away. No limit between 0 and "no limit", and no fair queue, is tested here.
- Bursts of 2 or 6 seconds, one GPU, one model, 512 slots. Many of the shapes are outside the region where the Studio answers, so a PASS does not widen that region.
- A PASS does not change a verdict in the product by itself. `PASS (provisional)` stays until a person decides.
