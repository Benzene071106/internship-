# The worst case: plan and pass marks

Written on 24 December 2026, before the run. It runs once, in the night from Sunday 27 to Monday 28 December, not before 20:00 IST, on a quiet GPU. A failure stands. If someone else appears on the GPU, the test stops at once and starts again from the beginning in a quiet moment of the same night. If none comes, there is no result.

## What happens

`python -m stress.worst_case` starts one vLLM with the settings of J7 to J9 (Qwen3-32B-FP8, 2,048 slots), and the real Gateway, GPU exporter, Prometheus with every production rule, Alertmanager, notifier and probe. Two ordinary teams each send one request per second on average, 512 prompt tokens and 128 output tokens, from start to end.

| # | Event | What happens | Lasts | Then |
|---:|---|---|---|---|
| 1 | `quiet` | nothing | 300 s | nothing |
| 2 | `creeping-overload` | clients of team `research` (1024 in, 448 out) join one by one over 300 s, up to 1.25 times what fits in the KV cache | 480 s | they stay |
| 3 | `hang-in-overload` | the vLLM engine is paused; its API server still answers | 180 s | 120 s |
| 4 | `crash-in-overload` | vLLM is killed, 60 s later the Gateway too. 60 s later both start again, while every client keeps asking | until vLLM is back, and 120 s | the flood ends, 600 s |
| 5 | `sudden-flood` | clients of team `evals` (1024 in, 64 out) all start at once, 0.75 times the KV cache | 300 s | 600 s |

With warm-up and two starts of vLLM it takes about 70 to 100 minutes. From event 2 on, the [Gateway attack](../gateway_worst.md) runs for 25 minutes against the same vLLM, through a second Gateway of its own. It adds up to 8 short requests per second (64 tokens in, 32 out). F3 does not see them, because they are not in the log of the first Gateway.

## Pass marks

Each part has its own verdict. The whole test passes only if every part does. F4 has more marks of its own for the same run ([plan](../f4_worst_case.md)): the Gateway writes down which requests it expects to be late, and `python -m forecast.worst_case` judges that and v3 separately, once.

| Part | Passes if |
|---|---|
| Service | at least 99% of the ordinary requests get their whole answer in the last 5 minutes before event 5, and in the last 5 minutes of the test |
| Alerts | no page is open before event 2; a page is open at some time during events 2 and 5, when the hang ends, and in the 5 minutes after the crash; no page is open at the end |
| F1 | the TTFT p95 of the ordinary teams in event 1, and that of the flood in the first 240 s of event 5, both lie inside the F1 v2 band |
| F2 | v4 says PASS for the traffic of event 1 and RISKY for both floods, at a TTFT target of 3 s, and the measurement agrees each time |
| F3 | v4 names `research` in event 2 and `evals` in event 5, for both ordinary teams |
| F4 | v3 gives no warning before event 2, and in event 2 it warns before the ordinary teams' TTFT p95 first exceeds 3 s |
| Gateway | the attack test passes by its own marks |

The run is not scored if fewer than 99% of the requests succeed in the warm-up. Scored once with `python -m stress.worst_case --score DIR`.

## What I expect

**F3 will fail event 2, so the whole test will probably FAIL.** On the simulator v4 answers UNSURE for both teams there. The log holds the arrivals that the full server let through. When the replay removes even a small team, that is enough to empty the queue, so an innocent team gets half of the blame. [v5](f3_v5_prereg.md), written because of this finding, names the right team in both floods on the simulator. It is judged beside v4 by the same mark and has its own verdict, but the verdict of the whole test counts v4.

The rest passes on the simulator: F4 warns 180 s after the flood begins, 75 s before the teams get slow. What could still go wrong:

- **Service:** hundreds of clients ask at once when vLLM comes back.
- **Alerts:** burn-rate alerts look back over an hour and may still be open at the end.
- **F1:** its band knows one kind of request at a time. In event 5 the ordinary teams run beside the flood. At 1.0 times the KV cache and more this alone pushed the simulated value out of the band, so I chose 0.75. **F1 is therefore not tested on mixed load at the limit, and is known to be too low there.**

## Limits

- One run. Each part is judged on one or two cases, so a pass is an example and no rate.
- F4 is not judged on event 5: nothing announces a flood that starts within a second.
- The flood, the shapes and the order are our choice. A broken GPU, a full disk and a lost network are not tested.
- Our container does not see other people's processes, only their memory. A visitor who computes without taking memory goes unnoticed.
