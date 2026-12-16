# T4 breach backtest

Hardware: Tesla T4, Qwen/Qwen2.5-0.5B-Instruct. Observed TTFT p95 is MEASURED. Predictions are MODELED: each comes from the F1 model form refit with that point's shape held out ([T4 validation](t4_validation.md)). Command: `python scripts/t4_breach_backtest.py 3`.

A point is a breach when its TTFT p95 exceeds the SLO. The SLO of 3 s is the configured TTFT p95 target in `configs/slos.yaml`; 5 s and 1 s are sensitivity checks.

| SLO (s) | Held-out points | Breaches caught | Breaches missed | False alarms | Correctly clear |
|---:|---:|---:|---:|---:|---:|
| 3 | 16 | 6 | 0 | 0 | 10 |
| 5 | 16 | 4 | 0 | 0 | 12 |
| 1 | 16 | 10 | 0 | 0 | 6 |

Reading: at the configured SLO the held-out calls were all correct on this sweep. Read it with care:

- TTFT on this sweep grows almost in proportion to concurrency, so points sit far from the threshold except one (modeled 3.03 s against measured 3.33 s at 3 s SLO).
- The model parameters are refit on T4, the sweep never reaches KV saturation, and there are only 16 points.
- This does not show the B200 behaviour. The B200 backtest in [F2 backtest](f2_backtest.md) had 25 false alarms and no PASS verdicts, so the two results should be read side by side, not averaged.
