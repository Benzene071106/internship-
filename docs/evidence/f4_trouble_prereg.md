# F4 in slow trouble and in no trouble: preregistration

Written 24 December 2026, before the run and before J3 has a result. Predictions are SIMULATED, collected values will be MEASURED. Scored once. F4 v3 and v4 stay as they are.

**Question:** J3 replays bursty public traffic. Does F4 v3 also warn when load rises slowly to overload on real vLLM, and does it stay quiet when the server is calm or stalled?

## The run

13 episodes of 300 s in a fixed random order (seed 72), about 70 minutes, on Qwen3-32B-FP8 with `max_num_seqs=2048`. Every episode has two chats a second (300 tokens in, 128 out). On top:

- **Slow rise (6):** the rate of a second kind of request grows evenly from 0 for five minutes. Then everything that still runs is cancelled.
- **Rise that ends (2):** the same, but it stops after three minutes, before the cache is full.
- **Calm (2):** only the chats, and a steady load that fills about a third of the cache.
- **Stall (3):** a steady load. After two minutes the engine is paused for 90 s with SIGSTOP and then goes on. The API server still answers, as in a GPU hang.

The KV cache is read every 5 s, like the live server reads it. The live rule (`forecast.core.Watcher`) decides.

**If the run is stopped** (added 24 December 2026, before any start): it goes on with the episodes that are missing, on a new start of the same server. Every episode begins on an idle server, so it does not matter which start it comes from. An episode is measured again from its beginning if

- a stop, a visitor or a crash cut it off,
- the runner noted a visitor in it or in the minute after it,
- or the GPU was not idle right after it, while our own server had nothing to do.

Time and GPU decide this, never a result. The number of starts is reported with the result, and the folder keeps the log of every start.

## Pass marks

A warning is right if TTFT p95 breaks 3 s, or the cache is at least 95% full, within two minutes. Otherwise it is false.

| Answer | PASS needs |
|---|---|
| Slow rise | at least 80% of the rises that break the target are warned about at least 30 s before, **and** these are more than the false warnings in all eight rises. A forecast that never warns gets 0 minus 0. With fewer than 4 rises that break the target: NO VERDICT. |
| Calm | no false warning of v3 and no flag of v4 |
| Stall | no false warning of v3, also after the server goes on |
| Burst flag in a stall | at least 95% of the requests that v4 flags are really late. With fewer than 50 flags: NO VERDICT. |

**INVALID**, nothing is scored: more than 1% of the requests fail, a request is missing, a first token comes during a stall, more than 40% of the cache readings of an episode are missing, or somebody else used the GPU.

## Predictions

| Episode | Extra requests | Rate/s | Peak of the KV cache | Breach at | First warning | Lead | False warnings |
|---|---|---:|---:|---:|---:|---:|---:|
| rise | 512 in, 1500 out | 6.0 | 100% | 260 s | 200 s | 60 s | 0 |
| rise | 1024 in, 1024 out | 4.0 | 100% | 270 s | 215 s | 55 s | 0 |
| rise | 1024 in, 1024 out | 6.0 | 100% | 205 s | 160 s | 45 s | 0 |
| rise | 256 in, 2000 out | 6.5 | 100% | 265 s | 205 s | 60 s | 0 |
| rise | 2048 in, 512 out | 4.0 | 100% | 215 s | 165 s | 50 s | 0 |
| rise | 1500 in, 700 out | 4.0 | 100% | 240 s | 185 s | 55 s | 0 |
| rise that ends | 512 in, 1500 out | 6.0 | 78% | - | - | - | 0 |
| rise that ends | 1024 in, 1024 out | 6.0 | 75% | - | 170 s | - | 1 |
| calm | - | - | 1% | - | - | - | 0 |
| calm | 512 in, 1500 out | 1.5 | 30% | - | - | - | 0 |
| stall | - | - | 15% | 125 s | - | - | 0 |
| stall | 512 in, 1500 out | 1.5 | 79% | 125 s | 225 s | - | 2 |
| stall | 1024 in, 1024 out | 1.5 | 100% | 125 s | 225 s | - | 0 |

Expected: slow rise PASS, calm PASS, stall FAIL, burst flag in a stall PASS

**I expect v3 to fail the stall part.** After a stall of a busy server, everything that waited is read at once. The cache jumps, and the rule takes the jump for a trend. On a simulated server 20% slower it passes, because there the cache really fills. The mark was not softened for this: a warning of a full cache that never fills is a false alarm, also when the users have other trouble at that moment.

v3 cannot foresee a stall, and nothing here can. During the stall itself it says nothing, because the cache stands still. That is why the page for a dead server comes from the alerts, not from F4.

On simulated servers 20% slower, 15% faster and with 10% less cache, the slow-rise part passes too, with 5 or 6 of 6 warned in time.

**The test tool was checked too** (24 December 2026, SIMULATED). The first rise, the second rise that ends and the first two stalls ran live and in full length against a server that takes the step times of the simulation. Every breach came where the table says, and every first warning at most 10 s from it. So the tool measures what it should. Whether vLLM behaves like the simulation is what the run will show.

## Run it

```bash
python3 -m forecast.trouble --base URL --model NAME --pid PID --vllm-log FILE --out DIR
python3 -m forecast.trouble --score DIR      # afterwards, once
```

With `--resume` it goes on where a stopped start ended. Without it, a folder that already has episodes is refused.

`PID` must be our own server. It is resumed when the test ends or is stopped with `kill`. If the test is killed with `kill -9`, a helper process resumes it at most 2 minutes after the pause began. `DIR/result.json` appears only when the measurement is complete, and holds no result.
