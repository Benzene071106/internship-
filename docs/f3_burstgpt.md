# F3 Blame Attribution on BurstGPT Fit Split (Top 20 Busiest 10s Windows)

| Field | Value |
|---|---|
| Split & Filter | `fit` `[0, 4060800)`, excluding `response_tokens == 0` and `total_tokens > 4096` (72,141 kept rows) |
| Replay Scope | 20 busiest 10s bins (`2,742` requests) |
| Mechanism ID | `burstgpt-fit-top20-10s` |
| Status | `MODELED` |
| Total Modeled Excess (`excess_s`) | `641.4654` s |
| Non-Load Excess (`non_load_excess_s`) | `0.0` s |
| Confidence | `OK` (rankings agree under -10% and +10% load perturbations) |

## Shapley Shares & Load Sensitivity

| Group | Baseline Share (`shares_s`) | -10% Load (`minus_10_pct`) | +10% Load (`plus_10_pct`) |
|---|---:|---:|---:|
| `ChatGPT-API log` | `641.7283` s | `641.7266` s | `641.7244` s |
| `ChatGPT-Conversation log` | `0.3138` s | `0.3131` s | `0.3149` s |
| `GPT-4-API log` | `0.0` s | `0.0` s | `0.0` s |
| `GPT-4-Conversation log` | `-0.5767` s | `-0.5780` s | `-0.5773` s |
