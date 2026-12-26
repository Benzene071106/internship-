# Fault scorecard on a real GPU

The [first scorecards](scorecard.md) use a mock in place of vLLM. This one uses real vLLM on the B200, so it also tests whether the rules fit the metrics that vLLM really exports and the way it really fails.

**Label:** MEASURED, on one B200 with Qwen3-32B-FP8 and vLLM 0.11.1. In functional mode it runs beside another tenant with less memory. Then it measures alerts only, and none of its latencies may be used anywhere.

## Plan, fixed before the run

`python -m stress.scorecard_gpu` starts one vLLM with the reviewed launcher `b200/full_sweep.sh`. Around it run the real Gateway and GPU exporter as separate processes, Prometheus with every production rule and its full windows, Alertmanager with the production routing, the real notifier, and the synthetic probe. Two tenants each send one small request per second on average (64 tokens in, 32 out).

After 5 minutes of warm-up, nine events follow. The whole run takes about 95 minutes and up to 20 more for loading the model.

| # | Event | What happens | Must | Lasts | Then |
|---:|---|---|---|---|---|
| 1 | `quiet` | nothing | stay quiet | 240 s | 200 s |
| 2 | `tenant-over-cap` | a tenant sends 20 requests at once, every second, with a cap of 2 | stay quiet | 240 s | 200 s |
| 3 | `clients-give-up` | half of the clients leave after 0.5 s | stay quiet | 240 s | 200 s |
| 4 | `traffic-triples` | three times the requests | stay quiet | 240 s | 200 s |
| 5 | `gateway-crash` | the Gateway is killed | page | 300 s | 360 s |
| 6 | `gpu-exporter-dies` | the GPU exporter is killed | ticket, no page | 480 s | 200 s |
| 7 | `tenant-floods-the-gpu` | a tenant without a cap holds 1.25 times what fits in the KV cache (1024 tokens in, 64 out) | page | 600 s | 360 s |
| 8 | `engine-hangs` | the vLLM engine is paused; its API server still answers | page | 300 s | 360 s |
| 9 | `vllm-crash` | vLLM is killed | page | 300 s | 200 s |

A real GPU fault (XID, memory error) cannot be produced safely on a shared host, so none is tested.

## Scoring

The same as in the first scorecards: an incident belongs to the event during which it opened, up to 3 minutes after it ended. The four faults that must page give recall (pass mark 0.90, so all four). Precision must be at least 0.80 and pages per detected fault at most 1.5. PASS needs all three.

The run is invalid if fewer than 99% of the requests succeed during warm-up, or fewer than 95% in the minute before any later event. The first valid run counts and is scored once. If the rules change afterwards, that needs a new run, and this result stays.

## GPU gate

| Mode | Starts only if | Memory for vLLM |
|---|---|---|
| Normal | at most 2,048 MiB used and under 30% busy, in three samples | 85% |
| `--functional` | at least 90,000 MiB free and under 30% busy, in three samples; ends by 17:30 | 45% |

Functional mode is the [reviewed mode for a shared GPU](gpu_session.md#functional-mode). `full_sweep.sh` checks the memory again. The run pauses and kills only processes that it started.

## Expected

I expect a **pass**, less surely than on the mock. What could go wrong:

- vLLM's counters may stand still or disappear in a way the rules do not expect while the engine is paused.
- During the flood, `KVCacheWillSaturateIn10m` may page as well as `GatewayTTFTSlow`. That is two pages for one fault.
- After 5 minutes of pause, vLLM may not recover. Then event 9 is invalid, and so is the run.

## Results

None yet.

## Second plan: another order

Written on 26 December 2026, before either plan had a result on real vLLM. `--seed 2` draws new arrival times and shuffles events 2 to 8:

`quiet`, `traffic-triples`, `gateway-crash`, `clients-give-up`, `gpu-exporter-dies`, `tenant-floods-the-gpu`, `tenant-over-cap`, `engine-hangs`, `vllm-crash`

Marks and rules stay the same. It asks whether the alerts depend on what happened before. **Two harmless events now follow a fault**, so an alert that looks back over an hour may page there. That would count as a false page. I expect a pass, less surely than for the first order. It has its own verdict, and the first plan's verdict stays.
