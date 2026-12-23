# Prefix-cache sweep: preregistration

Written and committed before the run. Predictions are MODELED, collected values will be MEASURED. The run is scored once. Nothing changes after a value is read.

## The question

Many real prompts share a beginning, such as one system prompt. vLLM keeps the work for that part and skips it the next time. All our clean tests so far used prompts that share nothing. Does the simulator still predict TTFT p95 when 50% or 75% of every prompt is shared?

No constant was fitted on cached prompts. The simulator only assumes that a cached token costs no compute.

## The run

- 21 cells of 150 s on one server: Qwen3-32B-FP8, vLLM 0.11.1, one B200, `max_num_seqs=2048`. The order is shuffled (seed 71).
- Requests arrive at random (Poisson). The arrival times come from a seed (71), and the simulator uses the same times.
- Every cell has its own cache salt. One request fills the cache with the shared part before the cell starts.
- The third rate of each shape is above what the simulator says the server can do without the cache. Only 75% shared runs there. The uncached and half-shared versions would overload, and there the simulator counts the memory of shared blocks once per request, which is wrong.

## Verdict

| Verdict | Rule |
|---|---|
| PASS | the median TTFT p95 error over the 15 cells with a shared beginning is at most 20%, the same bar as J8 |
| FAIL | it is higher |
| INVALID | a request fails, another process comes or goes on the GPU, or in any cell the measured share of cached prompt tokens is more than 3 points away from the planned one |

Also reported, not part of the verdict: the error on the 6 cells with nothing shared, and the error of a prediction that ignores the cache. If the cells with nothing shared miss too, the cause is random arrivals, not the cache. J8 tests that first.

I expect PASS, but not with much room. A change of 5% in step time moves the predicted p95 of single cells by up to about 20% with a shared beginning and 40% without, and the fastest cells are under 0.1 s, where a few milliseconds of HTTP count.

## Predictions

| Prompt | Output | Shared | Requests/s | TTFT p50 (s) | TTFT p95 (s) | p95 if the cache did nothing (s) |
|---:|---:|---:|---:|---:|---:|---:|
| 1024 | 128 | 0% | 3 | 0.19 | 0.51 | 0.51 |
| 1024 | 128 | 50% | 3 | 0.11 | 0.19 | 0.51 |
| 1024 | 128 | 75% | 3 | 0.04 | 0.07 | 0.51 |
| 1024 | 128 | 0% | 5 | 0.40 | 1.11 | 1.11 |
| 1024 | 128 | 50% | 5 | 0.12 | 0.25 | 1.11 |
| 1024 | 128 | 75% | 5 | 0.05 | 0.09 | 1.11 |
| 1024 | 128 | 75% | 8 | 0.06 | 0.15 | 21.07 |
| 2048 | 256 | 0% | 1.5 | 0.35 | 0.77 | 0.77 |
| 2048 | 256 | 50% | 1.5 | 0.19 | 0.37 | 0.77 |
| 2048 | 256 | 75% | 1.5 | 0.11 | 0.17 | 0.77 |
| 2048 | 256 | 0% | 2.5 | 0.80 | 1.61 | 1.61 |
| 2048 | 256 | 50% | 2.5 | 0.21 | 0.52 | 1.61 |
| 2048 | 256 | 75% | 2.5 | 0.12 | 0.21 | 1.61 |
| 2048 | 256 | 75% | 4 | 0.17 | 0.36 | 24.24 |
| 3072 | 128 | 0% | 1.2 | 0.49 | 1.19 | 1.19 |
| 3072 | 128 | 50% | 1.2 | 0.26 | 0.49 | 1.19 |
| 3072 | 128 | 75% | 1.2 | 0.14 | 0.27 | 1.19 |
| 3072 | 128 | 0% | 2 | 0.74 | 1.68 | 1.68 |
| 3072 | 128 | 50% | 2 | 0.27 | 0.75 | 1.68 |
| 3072 | 128 | 75% | 2 | 0.15 | 0.27 | 1.68 |
| 3072 | 128 | 75% | 4 | 0.23 | 0.58 | 25.85 |

## Commands for the DGX

After J7, the alignment probe and J8. About 65 minutes. The launcher refuses if one of them is missing, if another job of ours waits or runs, or if anyone uses the GPU.

```bash
git clone -q -b claude/project-thread-ixukjo https://github.com/Benzene071106/internship- ~/prefix-run && cd ~/prefix-run
source ~/venvs/ops/bin/activate
nohup setsid bash scripts/run_probe.sh prefix > ~/prefix_run.log 2>&1 < /dev/null &
tail -f ~/prefix_run.log
```

Keep the whole `~/sweeps/prefix-*` folder. A stopped run has no score.

The rehearsal ran the whole client against a fake vLLM. Its steps cost what the simulator predicts, so it shows that the script works and nothing about whether the predictions are right.
