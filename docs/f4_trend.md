# F4 Rolling Trend and SLO Breach Forecasting - Estimated TTFT (Formula), Not Measured

held-out: not available

- **TTFT disclaimer:** Estimated TTFT (formula), not measured (`ttft_est = 0.15 + 0.0004 * mean_req + 0.03 * req_per_s` in `burstgpt_rows_to_series`); BurstGPT has no measured latency.
- **Held-out status:** `held-out: not available` (`held_rows=0`; local `data/BurstGPT_1.csv` has `raw_rows=74167`, `excluded=2026`, `kept_fit_rows=72141`). No claims about F4 accuracy are made without held-out data.
- **Reproducible script & setup:** Run `python -c "from scripts.replay_f4_burstgpt import main; main()"` with `step=10`, `rolling_window=60`, `horizon_windows=4`, `min_windows=6`, `origins_evaluated=8380`, `windows_total=83802`, `p99` targets (`1.2279`, `0.8514`, `0.8386`). `GPT-4-API log` and `-None` are excluded.

## Results Table (Estimated TTFT (Formula), Not Measured; Fit Split Only)

| Method | Group | p99 Target | Windows | Breach Win | Origins | True Alarms Scored | Alarms Fired | True Alarms | False Alarms | Missed Breaches | Precision % | Recall % | False Discovery % | ETA MAPE % | Mean Lead (s) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `online` | `ChatGPT-API log` | `1.2279` | `83802` | `839` | `8380` | `5` | `40` | `5` | `35` | `82` | `12.5` | `5.75` | `87.5` | `85.11` | `16.0` |
| `online` | `ChatGPT-Conversation log` | `0.8514` | `83802` | `842` | `8380` | `133` | `2042` | `133` | `1909` | `175` | `6.51` | `43.18` | `93.49` | `547.32` | `24.06` |
| `online` | `GPT-4-Conversation log` | `0.8386` | `83802` | `839` | `8380` | `121` | `1482` | `121` | `1361` | `216` | `8.16` | `35.91` | `91.84` | `531.3` | `26.45` |
| `batch` | `ChatGPT-API log` | `1.2279` | `83802` | `839` | `8380` | `0` | `0` | `0` | `0` | `87` | None | `0.0` | None | None | None |
| `batch` | `ChatGPT-Conversation log` | `0.8514` | `83802` | `842` | `8380` | `0` | `0` | `0` | `0` | `308` | None | `0.0` | None | None | None |
| `batch` | `GPT-4-Conversation log` | `0.8386` | `83802` | `839` | `8380` | `0` | `0` | `0` | `0` | `337` | None | `0.0` | None | None | None |
| `autoets` | `ChatGPT-API log` | `1.2279` | `83802` | `839` | `8380` | `81` | `83` | `81` | `2` | `6` | `97.59` | `93.1` | `2.41` | `0.62` | `10.12` |
| `autoets` | `ChatGPT-Conversation log` | `0.8514` | `83802` | `842` | `8380` | `0` | `4` | `0` | `4` | `308` | `0.0` | `0.0` | `100.0` | None | None |
| `autoets` | `GPT-4-Conversation log` | `0.8386` | `83802` | `839` | `8380` | `0` | `8` | `0` | `8` | `337` | `0.0` | `0.0` | `100.0` | None | None |
| `persistence` | `ChatGPT-API log` | `1.2279` | `83802` | `839` | `8380` | `83` | `85` | `83` | `2` | `4` | `97.65` | `95.4` | `2.35` | `100.0` | `10.24` |
| `persistence` | `ChatGPT-Conversation log` | `0.8514` | `83802` | `842` | `8380` | `8` | `76` | `8` | `68` | `300` | `10.53` | `2.6` | `89.47` | `100.0` | `21.25` |
| `persistence` | `GPT-4-Conversation log` | `0.8386` | `83802` | `839` | `8380` | `6` | `84` | `6` | `78` | `331` | `7.14` | `1.78` | `92.86` | `100.0` | `28.33` |

## Limits

- **Data size:** Local `data/BurstGPT_1.csv` has `raw_rows=74167`, `excluded=2026`, `kept_fit_rows=72141`, `held_rows=0` (~9.7 days), giving `83802` windows (`10.0s` each) across the three kept groups; `GPT-4-API log` and `-None` are excluded.
- **Held-out data:** `held-out: not available` (`held_rows=0`); no F4 accuracy claims are made.
- **Target:** Tighter per-group `ttft_p95_s` targets set to the **99th percentile (`p99`)** (`1.2279`, `0.8514`, `0.8386`) on estimated TTFT (formula), not measured.
- **Sampling step:** `step=10`, `rolling_window=60`, `horizon_windows=4`, `min_windows=6`, `origins_evaluated=8380` (`batch` fires `0` alarms on real `10s` slope steps because `ttft_slope_s_per_s < 0.002`).
