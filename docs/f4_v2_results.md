# F4-v2 chronological onset-only evaluation

## Evidence and protocol

- **Formula-generated TTFT.** BurstGPT records arrival timestamps and token lengths. Per-request TTFT is `0.15 + 0.0004 × prompt_tokens + 0.03 × group requests/s`. Within each 60 s window, take nearest-rank p99. Empty windows serve no requests and are assigned 0 for onset labeling. The per-group event threshold is the training-only 99th percentile of active-window labels, an experimental proxy threshold.
- **Measured TTFT.** No measured TTFT series is paired with these BurstGPT windows. There are no measured onset metrics in this report. The frozen historical F1 sweep contributes its measured client p50/p95 only. The predicted p99 extrapolates that ratio under a lognormal tail assumption.
- **Load inputs.** Request rate is observed from timestamp counts. Tokens in flight are estimated as token arrival rate × a fixed 2 s residence time. Forecast concurrency is the larger of request rate × 2 s and estimated in-flight tokens divided by the chosen shape's token count. Shape is chosen from training traffic and held fixed. F1 is extrapolated below its first observed level and capped at its highest grid level.
- **Split.** All four splits are inside the verified project FIT partition. The project's final held-out partition remains sealed. Training uses the first 9.7 days. The next four days calibrate residuals, the following four choose the alarm threshold, and all later FIT days form the test. A four-window horizon never crosses a split boundary.
- **Models.** F4-v2 uses hour-of-day harmonics, relative weekday terms and an equally weighted AutoETS load forecast, with a decaying correction from the latest observed load. AutoETS baselines and ensemble components are fitted once on training days. Seasonal-naive uses the same window one week ago. Persistence repeats the latest fully observed window.
- **Alarm policy.** Empirical residuals estimate the probability of a breach anywhere in the next four windows. Select the threshold on the validation split by maximizing recall with a 5% false-positive-rate budget. F4-v2 needs two consecutive eligible origins above threshold. The other methods alarm when their predicted path first crosses the target.
- **Scoring.** Origins already in breach are skipped. Scored positive origins can predict the same onset, so unique onsets are listed separately. ETA MAPE uses matching alarms with at least two windows until the onset, and lead time averages the observed time to onset over all matching alarms. Results from this 60 s, chronological, FIT-only protocol cannot be compared directly with [the earlier unsplit 10 s evaluation](f4_trend.md). Brackets show 95% percentile intervals from 1,000 resamples of whole test days, conditional on the fitted models. Undefined metrics are shown as —. These are proxy results without hardware verification.

| Split | Trace day range | Accepted requests |
|---|---:|---:|
| train | [0.0, 9.7) | 72,166 |
| calibration | [9.7, 13.7) | 208,355 |
| validation | [13.7, 17.7) | 120,364 |
| test | [17.7, 47.0) | 683,314 |

## Formula-generated TTFT results

| Group | Method | Positive origins | Alarms / hits | Precision % | Recall % | FDR % | ETA MAPE % | Lead s |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| ChatGPT-API log | F4-v2 | 154 | No alarm rule found on validation | — | — | — | — | — |
| ChatGPT-API log | persistence | 154 | 0 / 0 | — | 0.0 [0.0, 0.0] | — | — | — |
| ChatGPT-API log | seasonal-naive | 154 | 170 / 0 | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 100.0 [100.0, 100.0] | — | — |
| ChatGPT-API log | AutoETS | 154 | 0 / 0 | — | 0.0 [0.0, 0.0] | — | — | — |
| ChatGPT-Conversation log | F4-v2 | 662 | No alarm rule found on validation | — | — | — | — | — |
| ChatGPT-Conversation log | persistence | 662 | 0 / 0 | — | 0.0 [0.0, 0.0] | — | — | — |
| ChatGPT-Conversation log | seasonal-naive | 662 | 751 / 32 | 4.3 [2.2, 6.2] | 4.8 [2.4, 7.1] | 95.7 [93.8, 97.8] | 48.1 [34.4, 64.7] | 168.8 [145.7, 188.4] |
| ChatGPT-Conversation log | AutoETS | 662 | 0 / 0 | — | 0.0 [0.0, 0.0] | — | — | — |
| GPT-4-API log | F4-v2 | 106 | No alarm rule found on validation | — | — | — | — | — |
| GPT-4-API log | persistence | 106 | 0 / 0 | — | 0.0 [0.0, 0.0] | — | — | — |
| GPT-4-API log | seasonal-naive | 106 | 84 / 0 | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 100.0 [100.0, 100.0] | — | — |
| GPT-4-API log | AutoETS | 106 | 0 / 0 | — | 0.0 [0.0, 0.0] | — | — | — |
| GPT-4-Conversation log | F4-v2 | 581 | No alarm rule found on validation | — | — | — | — | — |
| GPT-4-Conversation log | persistence | 581 | 0 / 0 | — | 0.0 [0.0, 0.0] | — | — | — |
| GPT-4-Conversation log | seasonal-naive | 581 | 620 / 19 | 3.1 [0.9, 5.5] | 3.3 [0.9, 6.3] | 96.9 [94.5, 99.1] | 43.1 [18.1, 75.0] | 126.3 [96.9, 157.5] |
| GPT-4-Conversation log | AutoETS | 581 | 0 / 0 | — | 0.0 [0.0, 0.0] | — | — | — |

| Group | Unique onsets | Test days | Scored origins | Skipped ongoing | Proxy target s | Alarm threshold | Validation FPR % | Peak band coverage % | Mean width s | F1 shape | Below / above observed load % |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|
| ChatGPT-API log | 43 | 30 | 42,136 | 52 | 1.7089 | — | — | 80.6 | 1.401 | 256×64 | 100.0 / 0.0 |
| ChatGPT-Conversation log | 170 | 30 | 42,015 | 173 | 0.9615 | — | — | 93.6 | 0.938 | 256×512 | 100.0 / 0.0 |
| GPT-4-API log | 32 | 30 | 40,952 | 1,236 | 1.1450 | — | — | 87.2 | 0.502 | 256×512 | 100.0 / 0.0 |
| GPT-4-Conversation log | 168 | 30 | 42,007 | 181 | 1.2946 | — | — | 94.9 | 1.094 | 2048×512 | 100.0 / 0.0 |

## Threshold-free diagnostics

These scores use raw probabilities at eligible origins before debounce. PR-AUC is average precision (a step integral). Validation and test are scored separately. The diagnostics do not participate in threshold selection.

| Group | Split | Positive origins | Negative origins | ROC-AUC | PR-AUC | Max positive probability |
|---|---|---:|---:|---:|---:|---:|
| ChatGPT-API log | validation | 24 | 5,724 | 0.4950 | 0.0042 | 0.0000 |
| ChatGPT-API log | test | 154 | 41,982 | 0.5455 | 0.0046 | 0.0134 |
| ChatGPT-Conversation log | validation | 145 | 5,574 | 0.5000 | 0.0254 | 0.0173 |
| ChatGPT-Conversation log | test | 662 | 41,353 | 0.5000 | 0.0158 | 0.0173 |
| GPT-4-API log | validation | 9 | 5,743 | 0.5000 | 0.0016 | 0.0000 |
| GPT-4-API log | test | 106 | 40,846 | 0.5000 | 0.0026 | 0.0000 |
| GPT-4-Conversation log | validation | 76 | 5,656 | 0.5000 | 0.0133 | 0.0157 |
| GPT-4-Conversation log | test | 581 | 41,426 | 0.5000 | 0.0138 | 0.0157 |

## Comparison with seasonal-naive

No alarm rule was found on validation for any F4-v2 group. F4-v2 therefore has no thresholded test metrics to compare. Seasonal-naive was the only baseline with alarms.

All scored F4-v2 forecast loads were below the observed F1 concurrency range. The tail output depends on extrapolation at this load.

- ChatGPT-API log seasonal-naive percentages (95% day-bootstrap intervals) **precision** 0.0 [0.0, 0.0], **recall** 0.0 [0.0, 0.0], **FDR** 100.0 [100.0, 100.0].
- ChatGPT-Conversation log seasonal-naive percentages (95% day-bootstrap intervals) **precision** 4.3 [2.2, 6.2], **recall** 4.8 [2.4, 7.1], **FDR** 95.7 [93.8, 97.8].
- GPT-4-API log seasonal-naive percentages (95% day-bootstrap intervals) **precision** 0.0 [0.0, 0.0], **recall** 0.0 [0.0, 0.0], **FDR** 100.0 [100.0, 100.0].
- GPT-4-Conversation log seasonal-naive percentages (95% day-bootstrap intervals) **precision** 3.1 [0.9, 5.5], **recall** 3.3 [0.9, 6.3], **FDR** 96.9 [94.5, 99.1].

Reproduce from the repository root with the SHA-256-pinned public trace and the full F1 Git history. [BurstGPT source](https://github.com/HPMLL/BurstGPT)

```bash
python -m pip install statsforecast==2.0.3
python -m twin.f4_v2 --data data/BurstGPT_1.csv --out docs/f4_v2_results.md
```
