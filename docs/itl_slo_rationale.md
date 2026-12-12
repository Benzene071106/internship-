# ITL SLO Rationale

This note documents the rationale behind the provisional inter-token latency (ITL) `p95` targets in `configs/slos.yaml` (`0.05 s` for ChatGPT groups and `0.1 s` for GPT-4 groups) using the committed sweep results on the `results` branch (`Benzene071106/internship-`, commit `f29494892c4c9913247b77ec683f3fdbcc319261`, `2026-12-11T13:26:16Z`):

- `results/sweep/points_p256_o64.csv`
- `results/sweep/points_p256_o512.csv`
- `results/sweep/points_p2048_o64.csv`
- `results/sweep/points_p2048_o512.csv`

*(Note: `local_sweep/` in the local workspace is a gitignored copy of these sweep CSVs; cite the `results` branch paths and commit above for verification.)* All measurements below are from `Qwen/Qwen3-32B-FP8` runs (`window_s = 240`). `configs/slos.yaml` is left unchanged.

## 1. Current SLO Targets and Histogram Alignment

- `configs/slos.yaml` sets `itl_p95_s: 0.05` for `ChatGPT-API log` (line 6) and `ChatGPT-Conversation log` (line 10), and `itl_p95_s: 0.1` for `GPT-4-API log` (line 14) and `GPT-4-Conversation log` (line 18). Every target below is evaluated against **`itl_p95_s_client`** (client-side streaming ITL p95, which reflects user-perceived token spacing).
- `configs/gateway.yaml` (line 8) defines the ITL Prometheus bucket boundaries `[0.001, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0]`, placing `0.05 s` and `0.1 s` directly on existing bucket edges.

## 2. Measured ITL in Committed Sweep Results (`results` branch, `f294948`)

| File (`results` branch) | CSV Row | Concurrency | Prompt / MaxTok | `itl_mean_s` | `itl_p50_s` | `itl_p95_s` | `itl_p50_s_client` | `itl_p95_s_client` |
|---|---:|---:|---|---:|---:|---:|---:|---:|
| `results/sweep/points_p256_o64.csv` | 2 | 16 | p=256, o=64 | 0.02544 | 0.02278 | 0.04719 | 0.02555 | 0.02959 |
| `results/sweep/points_p256_o64.csv` | 3 | 32 | p=256, o=64 | 0.02730 | 0.02251 | 0.04693 | 0.02537 | 0.07116 |
| `results/sweep/points_p256_o64.csv` | 4 | 64 | p=256, o=64 | 0.02783 | 0.01870 | 0.04308 | 0.02329 | 0.05595 |
| `results/sweep/points_p256_o64.csv` | 5 | 128 | p=256, o=64 | 0.09410 | 0.01876 | 0.09013 | 0.09255 | 0.12507 |
| `results/sweep/points_p256_o64.csv` | 6 | 192 | p=256, o=64 | 0.13854 | 0.02009 | 0.50912 | 0.13843 | 0.17515 |
| `results/sweep/points_p256_o64.csv` | 7 | 256 | p=256, o=64 | 0.21938 | 0.03749 | 1.67604 | 0.24176 | 0.27423 |
| `results/sweep/points_p256_o64.csv` | 8 | 384 | p=256, o=64 | 0.20623 | 0.04848 | 0.72368 | 0.20167 | 0.26508 |
| `results/sweep/points_p256_o64.csv` | 9 | 512 | p=256, o=64 | 0.26298 | 0.06974 | 0.92954 | 0.27108 | 0.29032 |
| `results/sweep/points_p256_o512.csv` | 2 | 16 | p=256, o=512 | 0.02230 | 0.01918 | 0.04323 | 0.02229 | 0.02357 |
| `results/sweep/points_p256_o512.csv` | 3 | 32 | p=256, o=512 | 0.01724 | 0.01810 | 0.03305 | 0.01693 | 0.02026 |
| `results/sweep/points_p256_o512.csv` | 4 | 64 | p=256, o=512 | 0.02107 | 0.01897 | 0.04277 | 0.02025 | 0.02476 |
| `results/sweep/points_p256_o512.csv` | 5 | 128 | p=256, o=512 | 0.03878 | 0.02615 | 0.04986 | 0.04134 | 0.04775 |
| `results/sweep/points_p256_o512.csv` | 6 | 192 | p=256, o=512 | 0.05166 | 0.03624 | 0.06289 | 0.05434 | 0.06258 |
| `results/sweep/points_p256_o512.csv` | 7 | 256 | p=256, o=512 | 0.06408 | 0.03937 | 0.06737 | 0.06824 | 0.07803 |
| `results/sweep/points_p256_o512.csv` | 8 | 384 | p=256, o=512 | 0.06499 | 0.04276 | 0.09143 | 0.06460 | 0.07317 |
| `results/sweep/points_p256_o512.csv` | 9 | 512 | p=256, o=512 | 0.07632 | 0.06133 | 0.13055 | 0.07715 | 0.08065 |
| `results/sweep/points_p2048_o64.csv` | 2 | 16 | p=2048, o=64 | 0.06948 | 0.01885 | 0.37629 | 0.06742 | 0.08745 |
| `results/sweep/points_p2048_o64.csv` | 3 | 32 | p=2048, o=64 | 0.14277 | 0.01987 | 1.46227 | 0.15689 | 0.18032 |
| `results/sweep/points_p2048_o64.csv` | 4 | 64 | p=2048, o=64 | 0.22588 | 0.02337 | 1.78974 | 0.22491 | 0.31050 |
| `results/sweep/points_p2048_o64.csv` | 5 | 128 | p=2048, o=64 | 0.39368 | 0.06023 | 1.63640 | 0.40620 | 0.48848 |
| `results/sweep/points_p2048_o64.csv` | 6 | 192 | p=2048, o=64 | 0.50388 | 0.58057 | 1.03015 | 0.54026 | 0.56683 |
| `results/sweep/points_p2048_o64.csv` | 7 | 256 | p=2048, o=64 | 0.87487 | 0.66562 | 2.34797 | 0.68759 | 1.54164 |
| `results/sweep/points_p2048_o64.csv` | 8 | 384 | p=2048, o=64 | 0.83212 | 0.66596 | 2.31981 | 0.75534 | 1.42047 |
| `results/sweep/points_p2048_o64.csv` | 9 | 512 | p=2048, o=64 | 0.62859 | 0.61103 | 1.15960 | 0.67599 | 0.71237 |
| `results/sweep/points_p2048_o512.csv` | 2 | 16 | p=2048, o=512 | 0.02179 | 0.01756 | 0.02436 | 0.02163 | 0.02356 |
| `results/sweep/points_p2048_o512.csv` | 3 | 32 | p=2048, o=512 | 0.03029 | 0.01763 | 0.02450 | 0.03115 | 0.03480 |
| `results/sweep/points_p2048_o512.csv` | 4 | 64 | p=2048, o=512 | 0.04280 | 0.01776 | 0.02474 | 0.04306 | 0.04936 |
| `results/sweep/points_p2048_o512.csv` | 5 | 128 | p=2048, o=512 | 0.06960 | 0.03729 | 0.52691 | 0.07335 | 0.07751 |
| `results/sweep/points_p2048_o512.csv` | 6 | 192 | p=2048, o=512 | 0.09733 | 0.03873 | 0.60884 | 0.10603 | 0.10705 |
| `results/sweep/points_p2048_o512.csv` | 7 | 256 | p=2048, o=512 | 0.12243 | 0.03898 | 0.63472 | 0.12065 | 0.16592 |
| `results/sweep/points_p2048_o512.csv` | 8 | 384 | p=2048, o=512 | 0.11996 | 0.03938 | 0.63242 | 0.12022 | 0.16198 |
| `results/sweep/points_p2048_o512.csv` | 9 | 512 | p=2048, o=512 | 0.12195 | 0.03936 | 0.63526 | 0.12038 | 0.16101 |

## 3. Assessment Against `0.05 s` and `0.1 s` Targets (Evaluated on `itl_p95_s_client`)

- **ChatGPT target (`0.05 s`, evaluated on `itl_p95_s_client`) — `results/sweep/points_p256_o512.csv`:** Supported at concurrency 16..128 (rows 2..5): `itl_p95_s_client` is `0.02357 s` (row 2, c=16), `0.02026 s` (row 3, c=32), `0.02476 s` (row 4, c=64), and `0.04775 s` (row 5, c=128). Above concurrency 128 (rows 6..9), `itl_p95_s_client` exceeds `0.05 s`: `0.06258 s` (row 6, c=192), `0.07803 s` (row 7, c=256), `0.07317 s` (row 8, c=384), and `0.08065 s` (row 9, c=512).
- **ChatGPT target (`0.05 s`, evaluated on `itl_p95_s_client`) — `results/sweep/points_p256_o64.csv`:** Supported only at concurrency 16 (row 2, `itl_p95_s_client = 0.02959 s`). From concurrency 32 onward, `itl_p95_s_client` is above `0.05 s`: `0.07116 s` (row 3, c=32), `0.05595 s` (row 4, c=64), `0.12507 s` (row 5, c=128), `0.17515 s` (row 6, c=192), `0.27423 s` (row 7, c=256), `0.26508 s` (row 8, c=384), and `0.29032 s` (row 9, c=512).
- **GPT-4 target (`0.1 s`, evaluated on `itl_p95_s_client`) — `results/sweep/points_p2048_o512.csv`:** Supported for concurrency 16..128 (rows 2..5: `0.02356 s` at row 2, `0.03480 s` at row 3, `0.04936 s` at row 4, and `0.07751 s` at row 5). From concurrency 192 onward (rows 6..9), `itl_p95_s_client` exceeds `0.1 s`: `0.10705 s` (row 6, c=192), `0.16592 s` (row 7, c=256), `0.16198 s` (row 8, c=384), and `0.16101 s` (row 9, c=512).
- **GPT-4 target (`0.1 s`, evaluated on `itl_p95_s_client`) — `results/sweep/points_p2048_o64.csv`:** Supported only at concurrency 16 (row 2, `itl_p95_s_client = 0.08745 s`). From concurrency 32 onward (rows 3..9), `itl_p95_s_client` exceeds `0.1 s`: `0.18032 s` (row 3, c=32), `0.31050 s` (row 4, c=64), `0.48848 s` (row 5, c=128), `0.56683 s` (row 6, c=192), `1.54164 s` (row 7, c=256), `1.42047 s` (row 8, c=384), and `0.71237 s` (row 9, c=512).

## 4. Proposed SLO Values on `itl_p95_s_client` (Without Modifying `configs/slos.yaml`)

- **ChatGPT groups (`itl_p95_s_client`):** Keep `0.05 s` for short-context (`p=256`), low-to-moderate concurrency (`<= 128` for `o=512`, max `0.04775 s` in `results/sweep/points_p256_o512.csv` row 5; `<= 16` for `o=64`, `0.02959 s` in `results/sweep/points_p256_o64.csv` row 2). For `p=256, o=512` up to concurrency 512 (`itl_p95_s_client` up to `0.08065 s` in `results/sweep/points_p256_o512.csv` row 9), propose `0.085 s` (or `0.1 s` bucket edge) rather than `0.05 s`.
- **GPT-4 groups (`itl_p95_s_client`):** Keep `0.1 s` for `p=2048, o=512` up to concurrency 128 (`0.07751 s` in `results/sweep/points_p2048_o512.csv` row 5) and `p=2048, o=64` at concurrency 16 (`0.08745 s` in `results/sweep/points_p2048_o64.csv` row 2). For higher concurrency (`c >= 192` on `p=2048, o=512`, where `itl_p95_s_client` is `0.10705 s`–`0.16592 s` in rows 6..7) or `p=2048, o=64` at moderate load (`c=32..64`, `0.18032 s`–`0.31050 s` in rows 3..4), propose `0.18 s` (or `0.2 s` bucket edge) for moderate load and `0.35 s` (or `0.5 s` bucket edge) for heavy `p=2048, o=64` contention (`c >= 128`, `0.48848 s`–`1.54164 s` in rows 5..9).
