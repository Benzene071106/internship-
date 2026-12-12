# ITL SLO Rationale

This note documents the rationale behind the provisional inter-token latency (ITL) `p95` targets in `configs/slos.yaml` (`0.05 s` for ChatGPT groups and `0.1 s` for GPT-4 groups) against the measured ITL values in the saved sweep files under `local_sweep/` (`Qwen/Qwen3-32B-FP8`, 240 s windows). `configs/slos.yaml` is left unchanged.

## 1. Current SLO Targets and Histogram Alignment

- `configs/slos.yaml` sets `itl_p95_s: 0.05` for `ChatGPT-API log` (line 6) and `ChatGPT-Conversation log` (line 10), and `itl_p95_s: 0.1` for `GPT-4-API log` (line 14) and `GPT-4-Conversation log` (line 18).
- `configs/gateway.yaml` (line 8) defines the ITL Prometheus bucket boundaries `[0.001, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0]`, placing `0.05 s` and `0.1 s` directly on existing bucket edges.

## 2. Measured ITL in Saved Sweep Results

| File | CSV Row | Concurrency | Prompt / MaxTok | `itl_mean_s` | `itl_p50_s` | `itl_p95_s` | `itl_p50_s_client` | `itl_p95_s_client` |
|---|---:|---:|---|---:|---:|---:|---:|---:|
| `local_sweep/points_p256_o64.csv` | 2 | 16 | p=256, o=64 | 0.02544 | 0.02278 | 0.04719 | 0.02555 | 0.02959 |
| `local_sweep/points_p256_o64.csv` | 3 | 32 | p=256, o=64 | 0.02730 | 0.02251 | 0.04693 | 0.02537 | 0.07116 |
| `local_sweep/points_p256_o64.csv` | 4 | 64 | p=256, o=64 | 0.02783 | 0.01870 | 0.04308 | 0.02329 | 0.05595 |
| `local_sweep/points_p256_o64.csv` | 5 | 128 | p=256, o=64 | 0.09410 | 0.01876 | 0.09013 | 0.09255 | 0.12507 |
| `local_sweep/points_p256_o64.csv` | 6 | 192 | p=256, o=64 | 0.13854 | 0.02009 | 0.50912 | 0.13843 | 0.17515 |
| `local_sweep/points_p256_o64.csv` | 7 | 256 | p=256, o=64 | 0.21938 | 0.03749 | 1.67604 | 0.24176 | 0.27423 |
| `local_sweep/points_p256_o64.csv` | 8 | 384 | p=256, o=64 | 0.20623 | 0.04848 | 0.72368 | 0.20167 | 0.26508 |
| `local_sweep/points_p256_o64.csv` | 9 | 512 | p=256, o=64 | 0.26298 | 0.06974 | 0.92954 | 0.27108 | 0.29032 |
| `local_sweep/points_p256_o512.csv` | 2 | 16 | p=256, o=512 | 0.02230 | 0.01918 | 0.04323 | 0.02229 | 0.02357 |
| `local_sweep/points_p256_o512.csv` | 3 | 32 | p=256, o=512 | 0.01724 | 0.01810 | 0.03305 | 0.01693 | 0.02026 |
| `local_sweep/points_p256_o512.csv` | 4 | 64 | p=256, o=512 | 0.02107 | 0.01897 | 0.04277 | 0.02025 | 0.02476 |
| `local_sweep/points_p256_o512.csv` | 5 | 128 | p=256, o=512 | 0.03878 | 0.02615 | 0.04986 | 0.04134 | 0.04775 |
| `local_sweep/points_p256_o512.csv` | 6 | 192 | p=256, o=512 | 0.05166 | 0.03624 | 0.06289 | 0.05434 | 0.06258 |
| `local_sweep/points_p256_o512.csv` | 7 | 256 | p=256, o=512 | 0.06408 | 0.03937 | 0.06737 | 0.06824 | 0.07803 |
| `local_sweep/points_p256_o512.csv` | 8 | 384 | p=256, o=512 | 0.06499 | 0.04276 | 0.09143 | 0.06460 | 0.07317 |
| `local_sweep/points_p256_o512.csv` | 9 | 512 | p=256, o=512 | 0.07632 | 0.06133 | 0.13055 | 0.07715 | 0.08065 |
| `local_sweep/points_p2048_o64.csv` | 2 | 16 | p=2048, o=64 | 0.06948 | 0.01885 | 0.37629 | 0.06742 | 0.08745 |
| `local_sweep/points_p2048_o64.csv` | 3 | 32 | p=2048, o=64 | 0.14277 | 0.01987 | 1.46227 | 0.15689 | 0.18032 |
| `local_sweep/points_p2048_o64.csv` | 4 | 64 | p=2048, o=64 | 0.22588 | 0.02337 | 1.78974 | 0.22491 | 0.31050 |
| `local_sweep/points_p2048_o64.csv` | 5 | 128 | p=2048, o=64 | 0.39368 | 0.06023 | 1.63640 | 0.40620 | 0.48848 |
| `local_sweep/points_p2048_o64.csv` | 6 | 192 | p=2048, o=64 | 0.50388 | 0.58057 | 1.03015 | 0.54026 | 0.56683 |
| `local_sweep/points_p2048_o64.csv` | 7 | 256 | p=2048, o=64 | 0.87487 | 0.66562 | 2.34797 | 0.68759 | 1.54164 |
| `local_sweep/points_p2048_o64.csv` | 8 | 384 | p=2048, o=64 | 0.83212 | 0.66596 | 2.31981 | 0.75534 | 1.42047 |
| `local_sweep/points_p2048_o64.csv` | 9 | 512 | p=2048, o=64 | 0.62859 | 0.61103 | 1.15960 | 0.67599 | 0.71237 |
| `local_sweep/points_p2048_o512.csv` | 2 | 16 | p=2048, o=512 | 0.02179 | 0.01756 | 0.02436 | 0.02163 | 0.02356 |
| `local_sweep/points_p2048_o512.csv` | 3 | 32 | p=2048, o=512 | 0.03029 | 0.01763 | 0.02450 | 0.03115 | 0.03480 |
| `local_sweep/points_p2048_o512.csv` | 4 | 64 | p=2048, o=512 | 0.04280 | 0.01776 | 0.02474 | 0.04306 | 0.04936 |
| `local_sweep/points_p2048_o512.csv` | 5 | 128 | p=2048, o=512 | 0.06960 | 0.03729 | 0.52691 | 0.07335 | 0.07751 |
| `local_sweep/points_p2048_o512.csv` | 6 | 192 | p=2048, o=512 | 0.09733 | 0.03873 | 0.60884 | 0.10603 | 0.10705 |
| `local_sweep/points_p2048_o512.csv` | 7 | 256 | p=2048, o=512 | 0.12243 | 0.03898 | 0.63472 | 0.12065 | 0.16592 |
| `local_sweep/points_p2048_o512.csv` | 8 | 384 | p=2048, o=512 | 0.11996 | 0.03938 | 0.63242 | 0.12022 | 0.16198 |
| `local_sweep/points_p2048_o512.csv` | 9 | 512 | p=2048, o=512 | 0.12195 | 0.03936 | 0.63526 | 0.12038 | 0.16101 |

## 3. Assessment Against `0.05 s` and `0.1 s` Targets

- **Short-prompt, longer-output regime (`local_sweep/points_p256_o512.csv`, rows 2..5, concurrency 16..128):** Supports `0.05 s` (`itl_p95_s_client` rises from `0.02357 s` at row 2 to `0.04775 s` at row 5; `itl_p95_s` stays at `0.02357 s`..`0.04986 s`). Above concurrency 128 (`local_sweep/points_p256_o512.csv`, rows 6..9), `itl_p95_s_client` exceeds `0.05 s` (`0.06258 s`..`0.08065 s`) and reaches `0.13055 s` (`itl_p95_s`, row 9) at concurrency 512.
- **Short-prompt, short-output regime (`local_sweep/points_p256_o64.csv`, rows 2..4, concurrency 16..64):** `itl_p95_s` stays under `0.05 s` (`0.04719 s` at row 2, `0.04693 s` at row 3, `0.04308 s` at row 4), though `itl_p95_s_client` already reaches `0.07116 s` at row 3 and `0.05595 s` at row 4, and jumps above `0.1 s` from row 5 onward (`0.12507 s` at concurrency 128).
- **Long-prompt regimes (`local_sweep/points_p2048_o64.csv` rows 2..9 and `local_sweep/points_p2048_o512.csv` rows 4..9):** Measurements do **not** support `0.05 s` or `0.1 s` under heavy decode/prefill contention. Even at concurrency 16 in `local_sweep/points_p2048_o64.csv` (row 2), `itl_p95_s_client` is `0.08745 s` and `itl_p95_s` is `0.37629 s`; in `local_sweep/points_p2048_o512.csv`, `itl_p95_s_client` crosses `0.1 s` at concurrency 192 (`0.10705 s`, row 6) and `itl_p95_s` crosses `0.5 s` starting at concurrency 128 (`0.52691 s`, row 5).

## 4. Proposed SLO Values (Without Modifying `configs/slos.yaml`)

- Keep `0.05 s` only as a low-concurrency / short-context target (`p=256`, concurrency `<= 128` for `o=512` or `<= 64` for `o=64`), or propose `0.08 s` (`itl_p95_s_client` up to concurrency 512 on `p=256, o=512`, row 9 `0.08065 s`) for conversational/API streaming under moderate load.
- For higher-concurrency or `p=2048` workloads where `itl_p95_s_client` reaches `0.10705 s`–`0.29032 s` (`local_sweep/points_p2048_o512.csv` row 6 `0.10705 s`, `local_sweep/points_p256_o64.csv` row 9 `0.29032 s`), propose `0.15 s` for moderate-load tiers and `0.30 s` for burst/long-context tiers, paired with tenant/group-aware BurstGPT workload calibration.
