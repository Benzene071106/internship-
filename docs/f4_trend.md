# F4 Trend + Forecast (Partner B)

- Rolling window: "10.0s", minimum history N = 6 windows ("60.0s").
- BurstGPT trace loader ("twinpipe.burstgpt.load") enforces "configs/burstgpt_split.yaml" (fit: [0, 4060800), heldout: [4060800, null)), excluding response_tokens == 0 and total_tokens > 4096.
- "twin.f4_trend.burstgpt_rows_to_series" and "backtest_burstgpt_rows" support 10.0s rolling-origin backtests on "BurstGPT_1.csv" (kept in gitignored "data/BurstGPT_1.csv" when present) as well as "tests/fixtures/burstgpt_sample.csv".
- Synthetic ramp baseline: MAPE = 36.46%, false-alarm rate = 0.0%; synthetic pure-noise baseline: MAPE = 0.0%, false-alarm rate = 0.0%.
- Online ("twin/f4_online.py"): River HoltWinters + ADWIN & PageHinkley on 10.0s windows (learn_one per window, zero look-ahead).
- Batch F4 ("twin/f4_trend.py"): EWMA, Theil-Sen slope & Page-Hinkley baseline.

## Synthetic 36x10s Window Comparison (Pending Real data/BurstGPT_1.csv)

Synthetic 36x10s (min_w=10, h=4) results only; data/BurstGPT_1.csv is not present locally. Real BurstGPT fit-split comparison and F3 blame attribution require obtaining data/BurstGPT_1.csv first.

| Method | Mode | Engine | Status |
|---|---|---|---|
| Online (twin/f4_online.py) | Streaming (learn_one) | River HoltWinters + ADWIN / PageHinkley | Implemented on b/f4-online (synthetic 36x10s run) |
| Batch F4 (twin/f4_trend.py) | Rolling-origin batch | EWMA, Theil-Sen & PageHinkley | Evaluated on synthetic 36x10s run |
| statsforecast AutoETS | Rolling / batch ETS | State-space AutoETS (2.1.1) | Installed in Python 3.13 (synthetic 36x10s run) |

This table uses 10 s windows and no train/test split over the whole file, so it can't be compared with [docs/f4_v2_results.md](docs/f4_v2_results.md).
