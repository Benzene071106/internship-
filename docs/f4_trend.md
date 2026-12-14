held-out: not available

# F4 Rolling Trend and SLO Breach Forecasting

## Alarm Rule and First 5 Forecasts

- **Alarm rule:** `MIN_WINDOWS=6`, `MIN_BREACH_SLOPE_S_PER_S=0.002`, `horizon=4`, `window_s=10.0`, `p99` target `1.2279` for `ChatGPT-API log`.
- **First 5 forecasts (`o=6, 7, 8, 9, 10` on `{g: ws[:o]}`):** `slo_breach_eta_s=None`, `confidence=INSUFFICIENT_DATA` (other default groups had `0` windows in the single-group dict, so `min(counts)` was `0 < 6`).
- **Finding (`STEP10_ROLL60`):** Across `origins_checked=8380` (`step=10`, rolling window up to `60` windows), `alarms_fired=0`, `true_alarms=0`, `false_alarms=0`, `eta_events_scored=0`—no window met the breach forecast alarm condition (`ttft_slope_s_per_s >= 0.002` with breach projection).

## Results Table (Batch F4, Fit Split Only)

| Group | p99 Target | Windows Total (`tot_win`) | Breach Windows (`breach_win`) | ETA Events Scored | Alarms Fired (`alarms_sampled`) | True Alarms | False Alarms |
|---|---:|---:|---:|---:|---:|---:|---:|
| `ChatGPT-API log` | `1.2279` | `83803` | `839` | n/a (no events scored) | `0` | `0` | `0` |
| `ChatGPT-Conversation log` | `0.849` | `83803` | `841` | n/a (no events scored) | `0` | `0` | `0` |
| `GPT-4-API log` (no usable data — `0.15` floor from missing data) | `0.15` | `83803` | `83803` | n/a (no events scored) | `0` | `0` | `0` |
| `GPT-4-Conversation log` | `0.8454` | `83803` | `839` | n/a (no events scored) | `0` | `0` | `0` |

## Limits

- **Data size:** Local `data/BurstGPT_1.csv` has `fit_rows=74167`, `held_rows=0`, `max_ts=838021.0` (~9.7 days), producing `tot_win=83803` windows at `window_s=10.0`; full 47+ day BurstGPT trace is not present locally.
- **Held-out data:** `held-out: not available` (`held_rows=0`); no F4 accuracy claims are made.
- **Target:** Tighter per-group `ttft_p95_s` targets set to the **99th percentile (`p99`)** of each local series; `GPT-4-API log` (`0.15`) reflects a floor value from missing data (`83803` of `83803` windows), marked as no usable data, and `-None` is excluded.
- **Sampling step:** `STEP10_ROLL60` checked `origins_checked=8380` with `step=10` and `h=4` (`340 passed, 3 skipped in 84.62s (0:01:24)` in `pytest -q`).
