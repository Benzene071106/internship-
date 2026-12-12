# F4 Trend + Forecast (Partner B)

- Rolling window: "10.0s", minimum history N = 6 windows ("60.0s").
- BurstGPT trace loader ("twinpipe.burstgpt.load") enforces "configs/burstgpt_split.yaml" (fit: [0, 4060800), heldout: [4060800, null)), excluding response_tokens == 0 and total_tokens > 4096.
- "twin.f4_trend.burstgpt_rows_to_series" and "backtest_burstgpt_rows" support 10.0s rolling-origin backtests on "BurstGPT_1.csv" (kept in gitignored "data/BurstGPT_1.csv" when present) as well as "tests/fixtures/burstgpt_sample.csv".
- Synthetic ramp baseline: MAPE = 36.46%, false-alarm rate = 0.0%; synthetic pure-noise baseline: MAPE = 0.0%, false-alarm rate = 0.0%.
- Online ("twin/f4_online.py"): River HoltWinters + ADWIN & PageHinkley on 10.0s windows (learn_one per window, zero look-ahead).
- Batch F4 ("twin/f4_trend.py"): EWMA, Theil-Sen slope & Page-Hinkley baseline.

## 3-Way BurstGPT 10s Window Comparison (Online vs. Batch F4 vs. statsforecast AutoETS)

| Method | Mode | Engine | ETA MAPE | False-Alarm Rate | Status |
|---|---|---|---|---|---|
| Online (`twin/f4_online.py`) | Streaming (`learn_one`) | River `HoltWinters` + `ADWIN` / `PageHinkley` | 0.0% | 100.0% | Implemented on `b/f4-online` (36x10s synthetic run, min_w=10, h=4) |
| Batch F4 (`twin/f4_trend.py`) | Rolling-origin batch | EWMA, Theil-Sen & Page-Hinkley | 0.0% | 0.0% | 23 origins evaluated (36x10s synthetic run, min_w=10, h=4) |
| `statsforecast` `AutoETS` | Rolling / batch ETS | State-space `AutoETS` (`2.1.1`) | 0.0% | 0.0% | Installed in Python 3.13; evaluated on 36x10s synthetic run |
