# F4 Rolling Trend and SLO Breach Forecasting - Estimated TTFT (Formula), Not Measured

held-out: not available

- **TTFT disclaimer:** Estimated TTFT (formula), not measured (`ttft_est = 0.15 + 0.0004 * mean_req + 0.03 * req_per_s` in `burstgpt_rows_to_series`); BurstGPT has no measured latency.
- **Held-out status:** `held-out: not available` (`held_rows=0`; local `data/BurstGPT_1.csv` has `raw_rows=74167`, `excluded=2026`, `kept_fit_rows=72141`). No claims about F4 accuracy are made without held-out data.
- **Reproducible setup:** Evaluated across `ChatGPT-API log` (`origins_evaluated=8295`, `breach_onsets=4`, `p99=1.2279`), `ChatGPT-Conversation log` (`origins_evaluated=8304`, `breach_onsets=300`, `p99=0.8514`), and `GPT-4-Conversation log` (`origins_evaluated=8296`, `breach_onsets=331`, `p99=0.8386`) with `step=10`, `rolling_window=60`, `horizon_windows=4`, `min_windows=6`, `window_s=10.0`, `windows_total=83802`.

## Results Table (Estimated TTFT (Formula), Not Measured; Fit Split Only)

| Method | Group | Breach Onsets | ETA Events | Recall % | False Discovery % | Mean Lead Time (s) | Origins Evaluated | Alarms Fired | True Alarms | False Alarms | Missed Breaches | ETA Error % |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `online` | `ChatGPT-API log` | `4` | `1` | `25.0` | `97.14` | `30.0` | `8295` | `35` | `1` | `34` | `3` | `too few events (n=1)` |
| `online` | `ChatGPT-Conversation log` | `300` | `93` | `41.67` | `93.66` | `24.24` | `8304` | `1972` | `125` | `1847` | `175` | `348.63` |
| `online` | `GPT-4-Conversation log` | `331` | `87` | `34.74` | `91.8` | `26.35` | `8296` | `1402` | `115` | `1287` | `216` | `370.33` |
| `batch` | `ChatGPT-API log` | `4` | `0` | `0.0` | `null` | `null` | `8295` | `0` | `0` | `0` | `4` | `too few events (n=0)` |
| `batch` | `ChatGPT-Conversation log` | `300` | `0` | `0.0` | `null` | `null` | `8304` | `0` | `0` | `0` | `300` | `too few events (n=0)` |
| `batch` | `GPT-4-Conversation log` | `331` | `0` | `0.0` | `null` | `null` | `8296` | `0` | `0` | `0` | `331` | `too few events (n=0)` |
| `autoets` | `ChatGPT-API log` | `4` | `0` | `0.0` | `100.0` | `null` | `8295` | `1` | `0` | `1` | `4` | `too few events (n=0)` |
| `autoets` | `ChatGPT-Conversation log` | `300` | `0` | `0.0` | `100.0` | `null` | `8304` | `3` | `0` | `3` | `300` | `too few events (n=0)` |
| `autoets` | `GPT-4-Conversation log` | `331` | `0` | `0.0` | `100.0` | `null` | `8296` | `2` | `0` | `2` | `331` | `too few events (n=0)` |
| `linear_3w` | `ChatGPT-API log` | `4` | `0` | `0.0` | `null` | `null` | `8295` | `0` | `0` | `0` | `4` | `too few events (n=0)` |
| `linear_3w` | `ChatGPT-Conversation log` | `300` | `0` | `0.0` | `null` | `null` | `8304` | `0` | `0` | `0` | `300` | `too few events (n=0)` |
| `linear_3w` | `GPT-4-Conversation log` | `331` | `0` | `0.0` | `null` | `null` | `8296` | `0` | `0` | `0` | `331` | `too few events (n=0)` |
| `seasonal_naive` | `ChatGPT-API log` | `4` | `0` | `0.0` | `null` | `null` | `8295` | `0` | `0` | `0` | `4` | `too few events (n=0)` |
| `seasonal_naive` | `ChatGPT-Conversation log` | `300` | `0` | `0.0` | `null` | `null` | `8304` | `0` | `0` | `0` | `300` | `too few events (n=0)` |
| `seasonal_naive` | `GPT-4-Conversation log` | `331` | `0` | `0.0` | `null` | `null` | `8296` | `0` | `0` | `0` | `331` | `too few events (n=0)` |

## Limits

- **Held-out data:** Held-out data is empty / not available (`held_rows=0`); no F4 accuracy claims are made.
- **Formula-based TTFT:** TTFT is formula-based (`ttft_est = 0.15 + 0.0004 * mean_req + 0.03 * req_per_s`), not directly measured latency.
- **Baseline comparison:** No method forecasts breach onsets usefully on this data. Online F4 detects `25.0%`, `41.67%` and `34.74%` of onsets (`ChatGPT-API log`, `ChatGPT-Conversation log`, `GPT-4-Conversation log`), but `97.14%`, `93.66%` and `91.8%` of its alarms are false, so it is not usable as an alert. `linear_3w` and `seasonal_naive` never alarm (`0.0%` recall), `batch` never alarms, and `autoets` fires only `1`, `3` and `2` times, all false. Because the baselines never alarm, they are not evidence that F4 is better. `ChatGPT-API log` has only `4` breach onsets, so its row is not informative. ETA error (`348.63%` and `370.33%` where `n >= 30`) is too large to be useful.
- **Data & sampling:** Local `data/BurstGPT_1.csv` has `raw_rows=74167`, `excluded=2026`, `kept_fit_rows=72141`, `83802` windows (`10.0s` each), `step=10`, `rolling_window=60`, `horizon_windows=4`, `min_windows=6`.
- **Comparability:** This evaluation uses 10 s windows with no train/test split, so it can't be compared with the chronological F4-v2 evaluation in [f4_v2_results.md](f4_v2_results.md).
