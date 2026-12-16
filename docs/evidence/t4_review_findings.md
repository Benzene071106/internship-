# T4 review findings

## Real-vLLM admission test

**MEASURED** on Kaggle Tesla T4 with Qwen/Qwen2.5-0.5B-Instruct. The source is `fair/fairness/results.md` in the local `t4_fairness.zip` (SHA-256 `4dedcdfd742d1e79bcc5e2cd8e84a575029c1171ecd5e47a031096a71762acae`). The medians are from 3 repeats per policy.

| Metric | Baseline | Burst cap |
|---|---:|---:|
| AIML p95 latency (ms) | 1256.450 | 2179.449 |
| CSE HTTP 429s | 0 | 584 |
| CSE served/offered | 1.000 | 0.027 |

The workload used tiny requests configured for 4-token replies. The run tested gateway admission control. Model throughput and B200 behaviour remain unverified. The protected-tenant latency improvement remains specific to the [CPU mock](fairness.md).

## KV-capped form check

**MODELED on MEASURED** T4 TTFT p95. The reference sweep stayed below KV saturation. The stress run forced the vLLM KV cache to 1024 GPU blocks. The local `t4_kvpressure_sweep.zip` (SHA-256 `d9dceec50d4a01e09ca807f067e561caa797bace3091ae000409ae1a10a6d579`) supplied the point CSVs and vLLM start log. Running [the refit](../../twin/t4_refit.py) on that archive reproduced the stress verdict. The breach counts use the [existing strict threshold rule](../../scripts/t4_breach_backtest.py) on those held-out predictions.

| T4 regime | Leave-one-shape-out median TTFT p95 APE | Verdict | Held-out points | Caught at 3 s | Missed | False alarms | Correct clear |
|---|---:|---|---:|---:|---:|---:|---:|
| Reference ([form check](t4_validation.md), [breach backtest](t4_backtest.md)) | 7.60% | PASS | 16 | 6 | 0 | 0 | 10 |
| KV-capped stress | 97.85% | FAIL | 16 | 11 | 0 | 3 | 2 |

The [B200 backtest](f2_backtest.md) remains separate, with 25 false alarms.
