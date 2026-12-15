# F2 verdict backtest on held-out B200 shapes

Run: `python -m twin.f2_backtest` · data: historical sweep `13158109` (Qwen3-32B-FP8, vLLM, one B200) · raw rows: [f2_backtest.json](f2_backtest.json)

Each of the four shapes is held out in turn. Model selection and fitting run on the other three shapes only (the full nested procedure). Every held-out point is then judged against both SLO targets (3 s and 5 s) using F2's rule, and the verdict is compared with the measured client TTFT p95.

| Result | Count |
|---|---:|
| Judgements (30 held-out points × 2 SLOs) | 60 |
| Measured SLO breaches | 35 |
| Breaches caught (RISKY) | 35 |
| **Missed breaches (PASS but breached)** | **0** |
| False alarms (RISKY but met the SLO) | 25 |
| PASS verdicts issued | 0 |
| Held-out points inside the predicted upper bound | 29 of 30 |

## What this means

- **Safe:** on shapes it never saw, F2 did not wave through a single real SLO breach.
- **Not yet useful for approving changes:** F2 also never says PASS. The predicted upper bound is roughly 2–2.4× the point prediction. That keeps the bound honest (29 of 30 measured values fall under it), but it is too wide to clear a 3 s or 5 s SLO. Out of sample, F2 acts as a conservative alarm, not an approver.
- The band was **not** narrowed to improve these numbers: tuning it on the same four shapes would leak the test data into the model. A new clean sweep (B200, or the Kaggle T4 run labelled as different hardware) is the honest way to tighten it.
- Four shapes is a small sample. Treat these counts as indicative, not as a measured rate.
