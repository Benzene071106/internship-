# J3: F4 v3 on latencies measured on the DGX

Status: PLAN, not run. Written before any measurement. It replaces the J3 sketch in [phase2_gpu_queue.md](phase2_gpu_queue.md).

**Question:** the rule was built and tested in a simulator. Does a real vLLM server give the same warning time?

## What runs

- 24 episodes of public BurstGPT traffic (FIT days only, 4 times faster than recorded), fixed in [f4_j3_episodes.json.gz](f4_j3_episodes.json.gz). Each has four minutes before the interesting moment and a minute and a half after.
- 15 were picked because the simulated server breaches with a full cache. 9 are near misses: the cache peaks between 50% and 90%, with no breach. The order is random. The choice looked at the simulator only, not at alarms.
- The server is the one of the F1 sweeps: Qwen3-32B-FP8, `max_num_seqs` 2048, 4,096 tokens, an idle GPU, no `FORCE`. Prompts are random tokens with one cache salt each, so nothing comes from the prefix cache. Every request is sent at its time, whatever the server does.
- Every 5 s the client reads the KV cache, running and waiting gauges of vLLM. TTFT is measured at the client.
- Duration: about 2 h 40 min, plus the start of the server. It may run overnight.

The sealed held-out part of BurstGPT is not used.

## Pass marks

The rule and its levels are those of [f4_v3_plan.md](f4_v3_plan.md): on at 100% projected, off below 70%, two readings in a row. PASS needs all of these, over the 24 episodes pooled:

1. At least 65% of the breaches with a full cache are warned about.
2. At least 50% of the alarms are right.
3. The median warning comes at least 30 s before the breach.
4. ROC-AUC at least 0.80 on calm ticks.
5. A higher useful F1 than the plain 40% cache level, the 8-requests-waiting rule and the TTFT trend.

With fewer than 5 breaches with a full cache there is no verdict. If more than 1% of the requests fail, or another process came or went on the GPU during the replay, the run is not valid. (The second reason was added on 23 December, before any run.) It is scored once.

Mark 2 is lower than the 65% of the simulated tests because the traffic was picked to be hard: 9 of the 24 episodes are near misses. In ordinary traffic near misses are rarer.

## What the simulator expects

| Server | Full-cache breaches warned | Alarms right | Median warning | ROC-AUC |
|---|---|---|---|---|
| as fitted | 13 of 14 | 13 of 21 | 35 s | 0.87 |
| 20% slower | 14 of 17 | 19 of 21 | 35 s | 0.91 |
| 15% faster | 7 of 8 | 7 of 13 | 30 s | 0.87 |
| 10% less cache | 14 of 15 | 14 of 23 | 42.5 s | 0.88 |

Marks 3 and 5 are close calls. On the slower server the TTFT trend scores higher than F4 v3 (0.77 against 0.51), which would be a FAIL.

## Run it

Needs this plan merged to main, a clean clone at main, and an idle GPU (at most 954 MiB). Never before J7 has started.

```bash
source ~/venvs/ops/bin/activate
git clone -q https://github.com/Benzene071106/internship- ~/j3-run && cd ~/j3-run && sha=$(git rev-parse --short=7 HEAD)
nohup setsid python3 -m forecast.j3 collect --gpu-index 0 --allocation "dgx-j3-$(date +%Y%m%d)" --out ~/sweeps/j3-$sha > ~/j3.log 2>&1 < /dev/null &
```

When `f1_grid_manifest.json` in that folder says `COMPLETE`:

```bash
python3 -m forecast.j3 score ~/sweeps/j3-$sha --json-out ~/f4_j3_score.json
```
