# DGX B200 fairness with distinct prompts (MEASURED, three launches)

Label: **MEASURED**. Three separate launches of `scripts/dgx_fairness.sh` on the DGX B200 on 18 Dec 2026 (run5, run6, run7), all with `DISTINCT_PROMPTS=1`, floods 100, 150 and 300, 3 repeats per policy. The shared `labuser-AI-31` account was used. The server was real vLLM 0.11.1 serving Qwen/Qwen3-32B-FP8 on one B200, behind the real gateway. Each prompt starts with a unique random request id, so prompts share no cached prefix. This removes the main limit of the [first session](dgx_fairness.md), whose identical prompts gave a prefix-cache hit rate of about 93.8%.

## Gate and status

Every launch has manifest status `completed` and `distinct_prompts` true. Each launch read 936 MiB and 0% GPU utilisation three times before and three times after the run, under the launcher limit of 2048 MiB and below 30% utilisation. The after-run samples bracket the run only. A fourth launch earlier the same morning (run4) failed at flood 150 with "Too many open files" and is not used. The cause was a soft file limit of 1024. Runs 5 to 7 raised it with `ulimit -n 65536` in the launch subshell.

## Evidence kept, and what is not

- Run5 and run6: the median rows of each flood's `results.md`, copied verbatim, in [run5_run6_median_rows.txt](dgx_fairness_distinct/run5_run6_median_rows.txt). Run6's flood 300 `results.md` and manifest were also recovered whole: [results](dgx_fairness_distinct/run6_flood300_results.md), [manifest](dgx_fairness_distinct/run6_manifest.json).
- Run7: the median rows, in [run7_median_rows.txt](dgx_fairness_distinct/run7_median_rows.txt), read from the terminal buffer.
- **Raw archives:** the three zips, with [SHA256SUMS](dgx_fairness_distinct/raw/SHA256SUMS), are committed under [raw/](dgx_fairness_distinct/raw/). They were pushed from the DGX itself, so no copy step could alter them. Each zip has manifest status `completed`, the three `gateway.jsonl` files and the vLLM log.
- **Cross-check:** all 18 median rows copied into the text files above match the `results.md` files inside the committed zips exactly. A pooled recompute of run7 flood 100 from `gateway.jsonl` with `scripts/summarize_gateway_log.py --flood 100` gave a baseline AIML end-to-end p95 of 10.54 s, consistent with the 10563.454 ms median of the three repeats.

## AIML end-to-end p95 (ms), median of 3 repeats within each launch

| Flood | Launch | Baseline p95 | Burst-cap p95 | Change |
|---|---|---:|---:|---:|
| 100 | run5 | 11022.638 | 6663.551 | -39.6% |
| 100 | run6 | 10996.208 | 6430.220 | -41.5% |
| 100 | run7 | 10563.454 | 5440.332 | -48.5% |
| 150 | run5 | 12410.858 | 5450.755 | -56.1% |
| 150 | run6 | 12233.160 | 6798.405 | -44.4% |
| 150 | run7 | 12890.530 | 6603.210 | -48.8% |
| 300 | run5 | 21541.622 | 5338.963 | -75.2% |
| 300 | run6 | 21461.002 | 6893.088 | -67.9% |
| 300 | run7 | 21376.639 | 6573.566 | -69.3% |

The three launches give these ranges for the fall in AIML end-to-end p95: 39.6% to 48.5% at flood 100, 44.4% to 56.1% at flood 150, and 67.9% to 75.2% at flood 300. AIML success rate was 1.000 in every cell. These figures are the p95 column. The p99 column is separate in each `results.md`.

## The price: flooding-tenant requests rejected

At the burst cap the CSE tenant had 184, 284 and 584 HTTP 429 responses per repeat at floods 100, 150 and 300, identical in all three launches. CSE served-to-offered was 0.080, 0.053 and 0.027. The AIML latency gain is bought with rejecting most of the flooding tenant's requests. It is a trade of CSE throughput for AIML latency, not a free speedup.

## What changed against the first session

- Baselines are much worse with distinct prompts: baseline p95 was 5508.467 ms at flood 100 and 6955.883 ms at flood 150 in the first session, against about 10.6 to 11.0 s and 12.2 to 12.9 s here. Part of the first session's baseline was the warm prefix cache. [Likely]
- The relative gain is larger here at the same floods (39.6% to 48.5% against 37.2% at flood 100; 44.4% to 56.1% against 50.3% at flood 150).
- The capped p95 varies more between launches (5440.332 to 6663.551 ms at flood 100) than the baseline does (10563.454 to 11022.638 ms). Quote ranges, not single numbers.

## Limits

- Three launches on one day, one account, one model. They are repeats, not independent environments.
- The tables are the harness's per-launch medians. They were not re-derived from the raw logs beyond the spot check above.
- The GPU was idle for the six readings of each launch. Nothing was measured during the run itself, and nothing recorded whether another job shared the GPU.
- Tenant identity is the unauthenticated `X-Group` header, so results assume trusted callers. [Known limits](../known_limits.md)
- TTFT, inter-token and server-side figures for these runs are in the raw archives but are not tabulated here. The tabulated breakdown is in the [first session](dgx_fairness.md) only.
