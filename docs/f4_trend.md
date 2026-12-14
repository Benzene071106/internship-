# F4 Trend + Forecast (Partner B)

- Rolling window: "10.0s", minimum history N = 6 windows ("60.0s").
- BurstGPT trace loader ("twinpipe.burstgpt.load") enforces "configs/burstgpt_split.yaml" (fit: [0, 4060800), heldout: [4060800, null)), excluding response_tokens == 0 and total_tokens > 4096.
- "twin.f4_trend.burstgpt_rows_to_series" and "backtest_burstgpt_rows" support 10.0s rolling-origin backtests on "BurstGPT_1.csv" (kept in gitignored "data/BurstGPT_1.csv" when present) as well as "tests/fixtures/burstgpt_sample.csv".
- Synthetic ramp baseline: MAPE = 36.46%, false-alarm rate = 0.0%; synthetic pure-noise baseline: MAPE = 0.0%, false-alarm rate = 0.0%.
- Online ("twin/f4_online.py"): River HoltWinters + ADWIN & PageHinkley on 10.0s windows (learn_one per window, zero look-ahead).
- Batch F4 ("twin/f4_trend.py"): EWMA, Theil-Sen slope & Page-Hinkley baseline.

## Real BurstGPT Fit-Split 10s Window Comparison ([0, 4060800), Local Trace 74,167 Rows / Max Timestamp 838,021s)

Evaluated on local `data/BurstGPT_1.csv` (`window_s=10.0`, `min_windows=6`, `horizon_windows=4`; `83,803` windows per group across `83,794` rolling origins). Split: `fit` is `[0, 4060800)` s (days 0–46; all 74,167 rows / days 0–9.7 in local `BurstGPT_1.csv`), `test/heldout` is `[4060800, null)` s (0 rows in local `BurstGPT_1.csv`), and window length is `10.0s`. Actual SLO breach windows (`ttft_p95_s >= target`) are `0` in this local trace, so `ETA events scored` is `n/a (no events scored)`. Synthetic tests remain unchanged.

| Method | Group | Windows Total | ETA Events Scored | Alarms Fired | True Alarms | False Alarms |
|---|---|---:|---|---:|---:|---:|
| Online (twin/f4_online.py) | ChatGPT-API log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
| Online (twin/f4_online.py) | ChatGPT-Conversation log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
| Online (twin/f4_online.py) | GPT-4-API log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
| Online (twin/f4_online.py) | GPT-4-Conversation log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
| Batch F4 (twin/f4_trend.py) | ChatGPT-API log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
| Batch F4 (twin/f4_trend.py) | ChatGPT-Conversation log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
| Batch F4 (twin/f4_trend.py) | GPT-4-API log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
| Batch F4 (twin/f4_trend.py) | GPT-4-Conversation log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
| statsforecast AutoETS | ChatGPT-API log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
| statsforecast AutoETS | ChatGPT-Conversation log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
| statsforecast AutoETS | GPT-4-API log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
| statsforecast AutoETS | GPT-4-Conversation log | 83,803 | n/a (no events scored) | 0 | 0 | 0 |
