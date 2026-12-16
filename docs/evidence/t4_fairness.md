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

Run `python scripts/summarize_gateway_log.py <gateway.jsonl>` on the extracted `fair/fairness/gateway.jsonl`. Use `--flood` for the run's offered CSE requests per second (default 300). The first `3 * (120 + 2 * flood)` rows are baseline; the rest are burst cap. The counts and latency statistics use HTTP 200 rows. Unavailable latency observations are omitted per metric. Percentiles select zero-based index floor(q times N) from the sorted observations. Each table entry pools all 3 repeats.

| Policy | Group | HTTP 200 | TTFT p50 (s) | TTFT p95 (s) | Mean ITL p50 (s) | E2E p50 (s) | E2E p95 (s) |
|---|---|---:|---:|---:|---:|---:|---:|
| baseline | AIML | 360 | 0.253 | 0.671 | 0.194 | 0.918 | 1.229 |
| baseline | CSE | 1800 | 0.256 | 0.672 | 0.194 | 0.917 | 1.223 |
| burst-cap | AIML | 360 | 0.052 | 0.069 | 0.418 | 1.305 | 2.186 |
| burst-cap | CSE | 48 | 0.077 | 0.099 | 0.725 | 2.237 | 2.275 |

### Flood sensitivity

**MEASURED on T4, one Kaggle session** for the flood-100 and flood-150 runs. The local source archive is `t4_fairness_flood.zip` (SHA-256 `e062e3d182a278abb8da08773d70a0e86f8b706e6c46c78f492b0d38c8afa398`). Run the summarizer with `--flood 100` on `fair/flood100/gateway.jsonl` and `--flood 150` on `fair/flood150/gateway.jsonl`. Values below pool three repeats for each policy.

| CSE offered requests/s | Policy | AIML HTTP 200 | TTFT p50 (s) | TTFT p95 (s) | Mean ITL p50 (s) | E2E p50 (s) | E2E p95 (s) |
|---:|---|---:|---:|---:|---:|---:|---:|
| 100 | Baseline | 360 | 0.066 | 0.501 | 0.363 | 1.151 | 1.980 |
| 100 | Burst cap | 360 | 0.051 | 0.065 | 0.417 | 1.309 | 2.190 |
| 150 | Baseline | 360 | 0.071 | 0.542 | 0.254 | 0.860 | 1.623 |
| 150 | Burst cap | 360 | 0.051 | 0.065 | 0.415 | 1.293 | 2.175 |

Across floods of 100, 150 and 300 requests/s, the cap cut AIML TTFT p95 from 0.501, 0.542 and 0.671 s to 0.065, 0.065 and 0.069 s respectively. It raised inter-token and end-to-end latency at every flood. Capped median mean ITL stayed roughly flat at about 0.415 s (0.415 to 0.418 s). The cause is unknown. Relative to baseline, gateway E2E p95 rose by 10.6%, 34.0%, and 77.9% at flood 100, 150, and 300, respectively (computed from the displayed values).

At flood 300, capped CSE served 48 of 1800 offered requests. The remaining 1752 received HTTP 429. These T4 runs test admission control with tiny requests. Model throughput and B200 serving remain unverified. [Separate CPU mock experiment](fairness.md)
