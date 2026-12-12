# F4 Trend + Forecast (Partner B)

- Rolling window: `10.0s`, minimum history `N = 6` windows (`60.0s`).
- BurstGPT trace loader (`twinpipe.burstgpt.load`) enforces `configs/burstgpt_split.yaml` (`fit: [0, 4060800)`, `heldout: [4060800, null)`), excluding `response_tokens == 0` and `total_tokens > 4096`.
- `twin.f4_trend.burstgpt_rows_to_series` and `backtest_burstgpt_rows` support 10.0s rolling-origin backtests on `BurstGPT_1.csv` (kept in gitignored `data/BurstGPT_1.csv` when present) as well as `tests/fixtures/burstgpt_sample.csv`.
- Synthetic ramp baseline: MAPE = 36.46%, false-alarm rate = 0.0%; synthetic pure-noise baseline: MAPE = 0.0%, false-alarm rate = 0.0%.
