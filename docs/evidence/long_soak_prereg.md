# Eight hours of the Gateway in front of real vLLM: plan and pass marks

Written on 26 December 2026, before the test has run. The marks are constants in `stress/long_soak.py` and are not changed after a result is read.

## Why

The [50-minute soak](../platform_test.md) on mock servers left one question open. The Gateway's memory went from 59 to 63 MiB, which is either a slow leak or a program that is still settling. Only a longer run can tell. A longer run also shows whether log rows get lost, and how often a request fails for no visible reason, against the web server that vLLM really uses.

## The test

One Gateway, not restarted, in front of one vLLM with 512 slots. It runs in one piece and not in rounds, because each round would start a new process and could tell no more than the old soak. It ends after 8 hours, or by Wednesday 30 December, 07:30 IST.

**It tests the Gateway of this branch, not the one on main.** This Gateway is newer (pull requests 218 and 220) and drops idle connections before vLLM closes them ([why](../platform_test.md)). So the number of failed requests says nothing about the version on main.

Clients come at random moments and do not wait for each other.

| Team | Per second | Prompt | Output | Special |
|---|---:|---:|---:|---|
| chat | 6 | 286 | 128 | 1 of 20 hangs up after the first piece; tokens per minute and per day are counted |
| long-prompts | 0.3 | 3030 | 64 | |
| long-answers | 1 | 46 | 600 | |
| whole-answers | 1 | 286 | 64 | not streamed |
| capped | 2 | 46 | 64 | may run one request at a time, so many are refused with 429 |

That is about 10 requests per second and about 300,000 in eight hours. It is a moderate load: about 1,500 output tokens per second. The fair queue is on. Every 15 s the test reads `/metrics`, as Prometheus would.

It pages nobody: there is no notifier, no Slack and no Jira in it.

## Pass marks

| Question | Mark |
|---|---|
| Does memory grow? | At most **1 MiB per hour**, from the median of the first third to the median of the last third of what follows the first hour. The old soak rose about 6 MiB per hour. |
| Do files stay open? | At most 20 more, between the same two thirds |
| Are log rows lost? | **None.** Every answer has exactly one row with the same team, outcome and tokens, and no row number is missing |
| Do requests fail? | At most **1 in 10,000**. A failed request got neither its whole answer nor a refusal by its own team's limit |
| Is anything left over? | No request is still counted when all clients have gone. Checked only if the test reaches its planned end. |

PASS needs all of them. Memory is judged after 4 hours at the earliest, because in a shorter run one step of Python's allocator looks like a leak.

Only reported, without a mark: the chat team's time to first token for each hour, and the memory of vLLM itself.

## If it has to stop

The runner stops it as soon as somebody else uses the GPU, and it is gone within seconds.

- `report.json` in the folder of the attempt holds everything that was measured. It is also written every 5 minutes.
- Requests that were running in the last 5 s before a stop do not count, because the stop itself broke them. If vLLM or the Gateway ends by itself, the last 20 s do not count, the report says so, and that is a finding of its own.
- After 4 hours or more the run counts as complete. Before that the runner starts a new one from the beginning. Hours of two attempts cannot be added up for memory, because a new process starts afresh.
- Failed requests and log rows are judged over all attempts together. Memory and files are judged on the longest attempt.

```
python3 -m stress.long_soak --score ~/sweeps/holiday-gateway-soak
```

## Rehearsal

60 minutes on 26 December against a stand-in for vLLM, at double load, with ten minutes counted as an hour. SIMULATED, and not a result: [data](long_soak_rehearsal.json).

- 74,440 requests: none failed, no row lost, wrong or double.
- Memory rose from 53 to 58.5 MiB. Most of the rise came in the first 13 minutes, in steps when more requests than ever before ran at once. It moved by less than 0.01 MiB in the last ten minutes. That looks like settling and not like a leak. It would also explain the old soak, but that is **not proven**, because this rehearsal had no PostgreSQL and no outages.
- A leak of 2 MiB per hour that was planted on purpose was measured as 2.01 and failed the test.
- With the real runner (`scripts/holiday.sh`, stand-ins for vLLM and `nvidia-smi`) the test was gone in less than a second when another user arrived, and began again when the GPU was quiet.

## What a PASS will not show

- **The shared limits in PostgreSQL**, which the old soak used and which are not on the DGX. If memory settles here, the rise of the old soak can still come from there.
- Sign-in with keys, several Gateways, or outages. The old soak and the drills cover those on mocks.
- More than eight hours.
