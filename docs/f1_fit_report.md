# F1 Curve Fit Report

| Shape | KV Cap | Beyond Rows | Fit Tput MAE | Fit TTFT MAE | LOSO Tput MAE | LOSO TTFT MAE |
|---|---:|---:|---:|---:|---:|---:|
| p2048_o512 | 186.53 | 4 | 41.78 | 3.43 | 534.85 | 27.87 |
| p2048_o64 | 226.09 | 3 | 16.26 | 4.03 | 1550.00 | 10.17 |
| p256_o512 | 621.75 | 0 | 461.36 | 1.14 | 2380.30 | 18.43 |
| p256_o64 | 1492.20 | 0 | 220.32 | 0.94 | 569.87 | 19.56 |

## Where Fits Are Poor & Caveats
- Provisional closed-loop sweep data; open-loop and repeat runs are pending.
- Sparse or noisy samples beyond KV capacity.
- Cross-shape LOSO throughput error is large when shapes differ in throughput scale and KV capacity.
