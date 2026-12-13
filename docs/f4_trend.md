# F4 Trend + Forecast (Partner B)

- Rolling window: "10.0s", minimum history N = 6 windows ("60.0s").
- BurstGPT trace loader ("twinpipe.burstgpt.load") enforces "configs/burstgpt_split.yaml" (fit: [0, 4060800), heldout: [4060800, null)), excluding response_tokens == 0 and total_tokens > 4096.
- "twin.f4_trend.burstgpt_rows_to_series" and "backtest_burstgpt_rows" support 10.0s rolling-origin backtests on "BurstGPT_1.csv" (kept in gitignored "data/BurstGPT_1.csv" when present) as well as "tests/fixtures/burstgpt_sample.csv".
- Synthetic ramp baseline: MAPE = 36.46%, false-alarm rate = 0.0%; synthetic pure-noise baseline: MAPE = 0.0%, false-alarm rate = 0.0%.
- Online ("twin/f4_online.py"): River HoltWinters + ADWIN & PageHinkley on 10.0s windows (learn_one per window, zero look-ahead).
- Batch F4 ("twin/f4_trend.py"): EWMA, Theil-Sen slope & Page-Hinkley baseline.

## Real BurstGPT Fit-Split 10s Window Comparison ([0, 4060800), 72,141 Kept Rows)

Evaluated on real `data/BurstGPT_1.csv` `fit` split (`[0, 4060800)`, `window_s=10.0`, `min_windows=6`, `horizon_windows=4`; 83,802 windows per group across 111 rolling origins on the trailing 120-window slice). Synthetic tests remain unchanged.

| Method | Mode | Engine | Window Count (per group) | ETA MAPE | False-Alarm Rate | INSUFFICIENT_DATA Count |
|---|---|---|---:|---:|---:|---:|
| Online (twin/f4_online.py) | Streaming (learn_one) | River HoltWinters + ADWIN / PageHinkley | 83,802 | 0.00% | 0.00% | 0 |
| Batch F4 (twin/f4_trend.py) | Rolling-origin batch | EWMA, Theil-Sen & PageHinkley | 83,802 | 0.00% | 0.00% | 0 |
| statsforecast AutoETS | Rolling / batch ETS | State-space AutoETS (2.1.1) | 83,802 | 0.00% | 0.00% | 0 |
