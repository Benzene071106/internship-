# The second worst case: plan and pass marks

Written on 26 December 2026, before the [first worst case](worst_case_prereg.md) had run and with no DGX result of F3 read. It runs once, in the night from Monday 28 to Tuesday 29 December, not before 20:00 IST, if the owner approves it. The first verdict stays, whatever this one says. A failure stands here too. Visitors on the GPU are treated as in the first one.

## What is new

The five events, their lengths, the server, the Gateway attack and all pass marks are those of the first worst case. New are the traffic and the versions that count.

| | First | Second |
|---|---|---|
| Ordinary requests | 512 in, 128 out | 768 in, 96 out, new arrival times |
| Creeping flood | team `research`, 1024 in, 448 out, 1.25 times the KV cache, asks again at once | team `imports`, 640 in, 512 out, 1.35 times, reads about 5 s before it asks again |
| Sudden flood | team `evals`, 1024 in, 64 out, 0.75 times | team `reports`, 2048 in, 128 out, 0.7 times |
| F3 that counts | v4, v5 beside it | v6, v4 and v5 beside it |
| F4 that counts | v3 | v6 (looks back the full 30 s), v3 beside it |
| Gateway | keeps idle connections to vLLM for 15 s | for 3 s, because vLLM closes them after 5 s |

F1 v2 and F2 v4 are unchanged. `python -m stress.worst_second --score DIR` scores once.

## What I expect

I chose the numbers once and then tried them on the simulator. **F3 will probably fail the creeping flood, and with it the whole test.** On the simulator v4, v5 and v6 all answer UNSURE there: v6 does not recognise clients that join over five minutes and pause, so an innocent team gets half of the blame. I kept the numbers. All other parts pass there: F1 expects 9.2 to 14.4 s for the sudden flood and the simulator gives 11.5 s; F4 warns 180 s after the creeping flood begins, 80 s before the ordinary teams get slow. v3 warns at the same reading, so this run may show no gain of F4 v6.

The simulator shares its equations with F1, F2 and F3. Agreement with it is no evidence about the GPU.

## Limits

Those of the first worst case. It is one more run, and two runs are two examples and no rate. The attack repeats the same requests as in the first one.
