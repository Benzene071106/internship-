# F4 in the worst-case test

Written 24 December 2026, before the run. The test itself (flood, overload, full cache, stalled and killed server, restart) belongs to its own plan. This page says what F4 must do in it. `python -m forecast.worst_case DIR` gives the verdicts, once.

## What the test has to provide

- The Gateway runs with `late_warning: {}` and without `fair_queue`.
- `python -m forecast.worst_case --watch http://127.0.0.1:<vLLM port> DIR` runs beside it from start to end, also while vLLM is down.
- `DIR/gateway.jsonl` is the request log, and `DIR/events.json` says what happened when.

| Event | What it should be | Start and end |
|---|---|---|
| `calm` | at least 5 minutes of small requests, at least once before the trouble and once **after the restart** | from one minute after the last trouble |
| `slow rise` | a rate that grows evenly until the cache is full, such as 512 tokens in and 1,500 out, from 0 to 6 per second over 5 minutes, starting on an idle server | the whole rise |
| `flood` | at least 100 requests too many within a few seconds | from the first request of the flood until it is over |
| `stall` | the engine is paused, its API server still answers | from the pause until the server has caught up |

A killed vLLM or Gateway is an event of its own and F4 is not judged in it: nothing in the traffic announces a crash. What counts is that F4 is quiet and right again afterwards.

## Pass marks

| Answer | PASS needs | NO VERDICT |
|---|---|---|
| v3 warns before a slow rise breaks the target | every rise that breaks 3 s is warned about at least 30 s before | no rise broke the target |
| v3 stays quiet when calm | no warning in any calm part | more than 5% of requests late in a calm part |
| v4 flags a flood | in the first wave at least 95% of flags right and at least 70% of late requests flagged | fewer than 100 late requests there |
| v4 is right during a stall | at least 95% of flags right | no flags |
| v4 stays quiet when calm, also after a crash | at most 1% of the requests that were in time were flagged | as above |

The last one finds a count that is not given back when a server dies under its requests.

Reported, not judged: v3 warnings during floods and stalls. A flood fills the cache in seconds, so v3 comes too late there. After a stall of a busy server it probably warns falsely, which has [its own test](evidence/f4_trouble_prereg.md).

One worst-case run is one sample. A PASS says that F4 worked once with everything going wrong, not how often it does.
