# DGX B200 fairness run (MEASURED, one session)

Label: **MEASURED**. One launch of `scripts/dgx_fairness.sh` on the DGX B200 on 17 Dec 2026, run by Ranveer (B) from the shared `labuser-AI-31` account. The server was real vLLM 0.11.1 serving Qwen/Qwen3-32B-FP8 on one B200 (`max_model_len` 4096, `max_num_seqs` 512, GPU memory utilisation 0.85). Requests went through the real gateway. The raw archive is [dgx-fairness-20261217T050129Z-EoYjVY.zip](dgx_fairness/dgx-fairness-20261217T050129Z-EoYjVY.zip), with the checksum in [SHA256SUMS](dgx_fairness/SHA256SUMS). The repository commit on the server was fb98986.

## Gate and label

The manifest status is `completed`. All three GPU readings before the run and all three after it were 936 MiB memory and 0% utilisation ([manifest](dgx_fairness/manifest.json)). The gate passed: the outer check then allowed at most 4096 MiB and below 30% utilisation, and the launcher's own check allowed at most 2048 MiB, so the binding limit was 2048 MiB and no reading exceeded 10%, so the run carries the plain label "B200 (DGX)" and not "shared-GPU". The after-run samples bracket the run only. They are not continuous evidence about neighbouring load during the run.

## Workload

Each request asked for 128 output tokens (EOS ignored) with a prompt of 256 repeated words, about 256 to 512 tokens. AIML offered 60 req/s for 2 s (120 requests per repeat). CSE flooded at 100 and 150 req/s for 2 s (200 and 300 requests per repeat). Each policy ran 3 repeats. The burst cap limits CSE to 16 in-flight requests. The gateway has no priority scheduler.

## Results (median of 3 repeats, successful AIML requests)

| Flood | Policy | AIML e2e p50 (ms) | AIML e2e p95 (ms) | CSE HTTP 429 per repeat | CSE served / offered |
|---|---|---:|---:|---:|---:|
| 100 | baseline | 5300.662 | 5508.467 | 0 | 1.000 |
| 100 | burst-cap | 3281.323 | 3458.902 | 184 | 0.080 |
| 150 | baseline | 6731.381 | 6955.883 | 0 | 1.000 |
| 150 | burst-cap | 3278.150 | 3453.778 | 284 | 0.053 |

AIML success rate was 1.000 in every repeat. The burst cap lowered AIML end-to-end p95 by 37.2% at flood 100 and by 50.3% at flood 150. Full tables: [flood 100](dgx_fairness/flood100_results.md), [flood 150](dgx_fairness/flood150_results.md).

## TTFT and inter-token latency

Recomputed from the raw `gateway.jsonl` files with `scripts/summarize_gateway_log.py --flood N`. These values pool the 3 repeats, so they differ slightly from the per-repeat medians above.

| Flood | Policy | AIML TTFT p95 (s) | AIML inter-token p50 (s) |
|---|---|---:|---:|
| 100 | baseline | 0.185 | 0.0410 |
| 100 | burst-cap | 0.087 | 0.0254 |
| 150 | baseline | 0.396 | 0.0521 |
| 150 | burst-cap | 0.086 | 0.0254 |

## Server state during the run (from the vLLM log)

The vLLM log has eight 10-second engine lines covering both floods ([archive](dgx_fairness/dgx-fairness-20261217T050129Z-EoYjVY.zip), `server/vllm_*.log`). Across them the server showed at most 420 running requests, 0 waiting requests in every line, GPU KV cache usage of at most 6.6%, and a prefix-cache hit rate of 93.5% to 93.8%.

- **No queueing, no KV pressure.** With 0 waiting requests and KV usage far below capacity, the baseline slowdown was not a queue or a full cache. It tracks the number of concurrent decodes: inter-token p50 was 0.0410 s and 0.0521 s at the two baseline floods, and 0.0254 s under the cap at both. [Likely]
- **The F2 KV validity gate does not apply here.** KV usage never came close to capacity, so this run is outside the regime where the twin is known to fail.
- **TTFT is optimistic.** The prompts are 256 repeated words, so about 93.8% of prompt tokens were prefix-cache hits. Prefill cost is understated. A workload with distinct prompts would show higher TTFT and may show a different size of effect.
- **Accepted flood requests also got faster.** The 48 CSE requests the cap admitted (16 per repeat, 3 repeats) had end-to-end p95 of 3.462 s at flood 100 and 3.455 s at flood 150, close to AIML under the cap.

## What this does and does not show

- The cap protected the AIML tenant on a real B200: lower TTFT, lower inter-token latency and lower end-to-end latency at both floods. The capped AIML latency was nearly the same at both floods.
- The protection came from rejecting most of the flooding tenant's requests: CSE served-to-offered was 0.080 and 0.053. This is a trade of CSE throughput for AIML latency, not a free gain.
- This differs from the T4 result, where end-to-end latency rose under the cap. The T4 run used a 0.5B model with 4-token requests. This run used a 32B model with 128-token requests. The cause of the difference was not tested. A guess is that with long decodes, rejecting the flood removes enough concurrent decoding to outweigh the cap's own cost. [Guessing]

## Limits

- The prompts are identical repeated words, so the prefix cache hit rate was about 93.8%. A later set of three launches with distinct prompts and a third flood level is in [distinct-prompt evidence](dgx_fairness_distinct.md); its baselines are about twice as slow and the relative gain is larger.
- One session, one launch, two floods (100 and 150). Flood 300 is covered only in the distinct-prompt launches.
- The GPU was idle during the three readings on each side. Nothing was measured during the run itself.
- The run used the shared lab account, and nothing recorded whether another job shared the GPU during the run.
- Tenant identity is the unauthenticated `X-Group` header, so the results assume trusted callers. [Known limits](../known_limits.md)
- Per-repeat spread is small (see the full tables), but three repeats from one launch are not independent sessions.
