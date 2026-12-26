# The whole chain, with a limit that needs no restart: plan

Written on 26 December 2026, before the test has run on a GPU, and before any GPU result of [the whole chain](whole_chain_prereg.md) existed. It is the same chain with the same rules. Only two things differ: the Gateway takes over a new limit while it runs, and the floods are new.

**Nobody approves anything in this test.** The proposer, the approver and the operator are scripted test identities.

## Why

The Gateway used to read its limits only when it started. Restarting a flooded one took about two minutes in the rehearsal, because its web server waits twice for up to 60 s for answers that are still running. In that time no team got an answer to a new request.

Now a running Gateway looks at its file every 5 s and follows `group_limits`. A flood that already waits at vLLM would still hold everybody up, so the newest waiting requests of a team that is over its new limit are refused with a 429, like new ones. An answer that has begun is never cut.

## Episodes

Eight floods, the first draw of seed 281226, frozen in [whole_chain_live_plan.json](whole_chain_live_plan.json). The two episodes without a culprit are not repeated, because no limit is set in them.

| Episode | Loud team | Prompt | Output | Per second | Predicted limit | Others' p95 with it | Let in |
|---|---|---:|---:|---:|---|---:|---:|
| 1 flood | Maths | 1952 | 144 | 7.94 | 16 | 2.1 s | 31% |
| 2 flood | Physics | 992 | 304 | 10.88 | 32 | 2.0 s | 25% |
| 3 flood | Biology | 1136 | 256 | 6.85 | 64 | 1.5 s | 50% |
| 4 flood | Maths | 896 | 272 | 8.13 | 128 | 3.1 s | 46% |
| 5 flood | Physics | 1312 | 256 | 7.67 | 32 | 1.9 s | 34% |
| 6 flood | Biology | 1952 | 64 | 10.6 | none | | |
| 7 flood | Maths | 1616 | 432 | 7.2 | 32 | 2.1 s | 27% |
| 8 flood | Physics | 1280 | 368 | 6.93 | 64 | 2.1 s | 39% |

Without the limit the simulation puts the others' p95 at 44 to 75 s. **In episode 6 the prediction is that the chain sets no limit**, because F2 calls the load behind it BORDERLINE. That episode then fails, for a reason that has nothing to do with the restart.

## Pass marks

The six marks of the whole chain, and two more:

| Mark | Meaning |
|---|---|
| in use at once | after `apply` and after `rollback`, the Gateway shows the new settings within 15 s |
| nobody cut off | of the other teams' requests sent from each change until 60 s after it, at most 1% get no answer (connection lost, or 502) |

The others are measured from 60 s after the limit instead of 15 s. Without a restart, the flood's answers that have begun still finish first, and the longest takes most of a minute. The predictions above describe the time after that.

**PASS:** at least 6 of the 8 floods, and no limit ever for a team that did not flood. It is 6 and not 7 because the prediction already gives episode 6 no limit.

```
python -m stress.whole_chain --live --base URL --model NAME --pid PID --vllm-log FILE --out DIR [--resume]    # 2048 slots
python -m stress.whole_chain --live --score DIR
```

## Rehearsal

| What | Result |
|---|---|
| All eight floods in real time, with the real Gateway and Console, on a stand-in for vLLM with the simulator's speed | 8 of 8 floods pass; the other teams' p95 with the limit at most 2.3 s |
| Time until a change was in use | 1.2 to 4.7 s |
| Requests of the other teams that got no answer because of a change | 0 |
| Measured p95 inside the twin's range | 14 of 16, the other two faster |
| Which floods get a limit, decided on 20 simulated servers with constants up to 15% off, and 20 with up to 30% | 40 of 40 have at least 6 floods; one has only 6 |

Episode 6 did get a limit in real time, because the measured load was slightly different. With the prediction of none, it can go either way.

MODELED, and flattering: the stand-in shares its rules with the twin and with F3. The 40 servers test only the decisions, not the change without a restart. The first try measured from 15 s after the limit: one flood of 2,016-token prompts then had a p95 of 4.6 s, close to the 5 s promise. That is why it is 60 s here.

## Limits of this plan

- The limits of the whole chain's plan hold here too.
- One Gateway process. Several Gateways that share a file each follow it, but at slightly different moments.
- A change of the fair queue still needs a restart.
