# The whole chain at once: plan

Written on 26 December 2026, before the test has run on a GPU. Every part of the twin has had tests of its own. This one asks whether they work one after the other, on a server that is in trouble at that moment.

**Nobody approves anything in this test.** The proposer, the approver and the operator are scripted test identities (`TEST-scripted-...`) with keys that exist for one episode. The Gateway, its settings and the history are copies in the test's own folder. The score repeats this. A PASS says that the steps work, not that a person would have agreed.

## One episode

1. Three teams send through the Gateway to real vLLM. One of them begins to flood after 45 s.
2. Every 10 s the test reads the Gateway's log. Once a team's first token p95 of the last minute is above 5 s, it asks F3. F3 has to name the same team twice in a row.
3. The twin compares limits of 128, 64, 32 and 16 requests at a time for that team, with loads measured from the log. This goes through the real Console.
4. F2 v4 judges the flood, and then the load that each limit lets through. The loosest limit that both the twin and F2 accept is proposed by one test identity and approved by another, in the Console.
5. `python -m twinloop change apply` writes the Gateway's settings, and the Gateway restarts. The flood goes on. The other teams are measured for 120 s, from 15 s after the restart.
6. `python -m twinloop change rollback`, and another restart. The flood still goes on for 150 s. If the others are slow again, the limit was what had helped, and not the restart.

Two of the ten episodes have no culprit, and nothing may be changed there: a busy server with half of its capacity in use, and an engine that hangs for 40 s.

## Episodes

The first draw of seed 271226, frozen in [whole_chain_plan.json](whole_chain_plan.json) with all predictions. Floods are 1.5 to 2.2 times what the simulated server can do. The other two teams always send 512 in / 128 out at 1.5 per second and 288 / 96 at 1 per second. Arrivals are random.

| Episode | Loud team | Prompt | Output | Per second | Predicted limit | Others' p95 with it | Let in |
|---|---|---:|---:|---:|---|---:|---:|
| 1 flood | Maths | 992 | 272 | 7.73 | 64 | 2.0 s | 47% |
| 2 flood | Physics | 768 | 144 | 19.89 | 32 | 2.1 s | 26% |
| 3 flood | Biology | 1024 | 176 | 14.08 | 32 | 2.2 s | 28% |
| 4 flood | Maths | 1248 | 384 | 8.64 | 64 | 2.2 s | 38% |
| 5 busy | Physics | 1808 | 368 | 1.49 | no change | | |
| 6 flood | Biology | 848 | 400 | 12.34 | 64 | 1.9 s | 31% |
| 7 flood | Maths | 1104 | 192 | 13.08 | 32 | 2.1 s | 26% |
| 8 stall | Physics | 2000 | 96 | 1.59 | no change | | |
| 9 flood | Biology | 944 | 272 | 9.21 | 64 | 2.1 s | 41% |
| 10 flood | Maths | 2016 | 224 | 7.24 | 16 | 1.7 s | 27% |

Without the limit the simulation puts the others' p95 at 45 to 70 s.

## Pass marks

A flood passes if all six hold:

| Mark | Meaning |
|---|---|
| right team named | F3 v5 names the loud team, twice in a row |
| limit applied | proposed, approved by somebody else, applied and rolled back, in this order in the history |
| F2 judged both loads right | RISKY for the flood, PASS for what the limit lets through |
| others recovered | with the limit, each other team's first token p95 is at most 5 s |
| slow again after the rollback | without it, at least one of them is above 5 s |
| settings restored | gateway.yaml is byte for byte what it was |

**PASS:** at least 7 of the 8 floods, no limit ever for a team that did not flood, and no change in the two episodes without a culprit. Anything else is FAIL.

Only reported: how often F3 v4 had named the team by then, whether the measured p95 lies inside the twin's range, how long each step took, and how many requests the restarts cost.

An episode that a visitor on the GPU disturbs is dropped before anybody looks at it, and measured again. Finished episodes stay. The run is scored once. Nothing is tuned on it.

```
python -m stress.whole_chain --base URL --model NAME --pid PID --vllm-log FILE --out DIR [--resume]    # 2048 slots
python -m stress.whole_chain --score DIR
```

## Rehearsal

| What | Result |
|---|---|
| Decisions of all ten episodes on 20 simulated servers, each constant up to 15% off | 20 of 20 PASS |
| The same with up to 30% | 20 of 20 PASS |
| Measured p95 inside the twin's range | 601 of 640 |
| Episodes 1 and 8 in real time, with the real Gateway and Console, on a stand-in with the simulator's speed | both pass; others' p95 with the limit 1.7 and 2.1 s, 40 s after the rollback |

MODELED, and flattering: the simulated servers share their rules with the twin and with F3. The real result is likely worse. The first version let F3 v4 decide and passed on 27 of 40 other simulated servers.

## What does not fit together

- **F2 cannot judge a limit.** It knows one team with one load, not a mix and not a limit. It is asked about the load that the twin expects behind the limit, as if that team were alone and sent at random. The mix is judged by the twin, which uses F2's margins.
- **With a promise of 50 ms between tokens the twin accepts none of these limits.** `configs/slos.yaml` promises that to two of its teams and 100 ms to the others; with 100 ms it accepts 16 requests at a time in 5 of the 8 floods and nothing in the other 3. This test promises only the first token, within 5 s, because otherwise the chain would end here.
- **F3 v4, the version in use, is weak while a flood still runs.** The log has only answered requests, so v4 sees a slowdown without the load behind it and says that load is not the reason. v5 was chosen for this test on 128 simulated floods: v4 named the team in 115, v5 in 127, and neither named a wrong one. v5 has no GPU result of its own yet.
- **Nothing in the product decides when to ask F3 or which limits to try.** The test does both, with the simple rules above. In the product that is a person.
- **A limit costs a restart.** The Gateway reads its settings only when it starts, and a flooded one took two minutes to stop in the rehearsal, because it waits twice for up to 60 s for answers that are still running. In that time it takes no new request from anybody.

## Limits of this plan

- One GPU, one model, steady floods of one shape each, clients that do not try again after a refusal.
- Eight floods. A PASS means that the chain worked in these cases, not an accuracy.
- F4, the alerts and the fair queue are not part of it. The worst-case test has the first two.
