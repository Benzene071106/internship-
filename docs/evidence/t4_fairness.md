# Real-vLLM tenant fairness on T4

**MEASURED.** The Kaggle Version 6 run used real vLLM 0.10.2, Qwen2.5-0.5B-Instruct and a Tesla T4. The CSE flood offered 300 requests/s. Both policies ran 3 repeats with tiny requests configured for 4-token replies. The source is the local `t4_fairness.zip` archive (SHA-256 `4dedcdfd742d1e79bcc5e2cd8e84a575029c1171ecd5e47a031096a71762acae`).

## Client-side results

From `fair/fairness/results.md` in the archive. Latency columns report successful AIML requests.

| Policy | Repeat | AIML p50 ms | AIML p95 ms | AIML p99 ms | AIML success rate | CSE HTTP 429 | AIML served/offered | CSE served/offered |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| baseline | 1 | 1004.770 | 1264.350 | 1288.876 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | 2 | 864.137 | 1156.622 | 1208.620 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | 3 | 963.943 | 1256.450 | 1295.700 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | median [min, max] | 963.943 [864.137, 1004.770] | 1256.450 [1156.622, 1264.350] | 1288.876 [1208.620, 1295.700] | 1.000 [1.000, 1.000] | 0.000 [0.000, 0.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] |
| burst-cap | 1 | 1315.203 | 2179.449 | 2249.918 | 1.000 | 584.000 | 1.000 | 0.027 |
| burst-cap | 2 | 1334.226 | 2198.655 | 2269.990 | 1.000 | 584.000 | 1.000 | 0.027 |
| burst-cap | 3 | 1313.676 | 2177.727 | 2248.347 | 1.000 | 584.000 | 1.000 | 0.027 |
| burst-cap | median [min, max] | 1315.203 [1313.676, 1334.226] | 2179.449 [2177.727, 2198.655] | 2249.918 [2248.347, 2269.990] | 1.000 [1.000, 1.000] | 584.000 [584.000, 584.000] | 1.000 [1.000, 1.000] | 0.027 [0.027, 0.027] |

## Gateway-side results

Run `python scripts/summarize_gateway_log.py <gateway.jsonl>` on the extracted `fair/fairness/gateway.jsonl`. The first 2160 rows are baseline, the rest burst cap. The counts and latency statistics use HTTP 200 rows. Unavailable latency observations are omitted per metric. Percentiles select zero-based index floor(q times N) from the sorted observations. Each table entry pools all 3 repeats.

| Policy | Group | HTTP 200 | TTFT p50 (s) | TTFT p95 (s) | Mean ITL p50 (s) | E2E p50 (s) | E2E p95 (s) |
|---|---|---:|---:|---:|---:|---:|---:|
| baseline | AIML | 360 | 0.253 | 0.671 | 0.194 | 0.918 | 1.229 |
| baseline | CSE | 1800 | 0.256 | 0.672 | 0.194 | 0.917 | 1.223 |
| burst-cap | AIML | 360 | 0.052 | 0.069 | 0.418 | 1.305 | 2.186 |
| burst-cap | CSE | 48 | 0.077 | 0.099 | 0.725 | 2.237 | 2.275 |

Under the cap, AIML first-token latency fell and inter-token latency rose. End-to-end time rose in both the gateway and client measurements. Capped CSE served 48 of 1800 offered requests, and the remaining 1752 received HTTP 429. The cause of the ITL rise remains unknown. This single T4 session tests admission control with tiny requests. Model throughput and B200 serving remain unverified. [Separate CPU mock experiment](fairness.md)
