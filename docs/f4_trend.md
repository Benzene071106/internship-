held-out: not available

# F4 Rolling Trend & SLO Breach Forecasting

- **Data source & split:** Local `data/BurstGPT_1.csv` (`fit_rows=74167`, `held_rows=0`, `max_ts=838021.0` s / ~9.7 days). Full 47+ day BurstGPT trace is not present locally; replayed using tighter per-group `ttft_p95_s` targets set to the **99th percentile (`p99`))** of each group series in the local fit trace (`window_s=10.0`).
- **p99 targets:** `ChatGPT-API log`: `1.2279`, `ChatGPT-Conversation log`: `0.849`, `GPT-4-API log`: `0.15`, `GPT-4Conversation log`: `0.8454`, `-None`: `0.15`.
- **Held-out status:** `held-out: not available` (`held_rows=0`). No claims about F4 accuracy are made without held-out data.

- **Method shown in table below:** Batch F4 (`twin/f4_trend.py`, EWMA + Theil-Sen slope + Page-Hinkley, `horizon_windows=4`, `step=50`).
| Group | p99 Target (`ttft_p95_s`) | Windows Total (`tot_win`) | Breach Windows (`breach_win`) | ETA Events Scored | Alarms Fired (`alarms_sampled`) | True Alarms | False Alarms |
|---|---:|---:|---:|---:|---:|---:|---:|
| `ChatGPT-API log` | `1.2279` | `83803` | `839` | n/a (no events scored) | `0` | `0` | `0` |
| `ChatGPT-Conversation log` | `0.849` | `83803` | `841` | n/a (no events scored) | `0` | `0` | `0` |
| `GPT-4-API log` | `0.15` | `83803` | `83803` | n/a (no events scored) | `0` | `0` | `0` |
| `GPT-4-Conversation log` | `0.8454` | `83803` | `839` | n/a (no events scored) | `0` | `0` | `0` |
| `-None` | `0.15` | `83803` | `83803` | n/a (no events scored) | `0` | `0` | `0` |
