# KV-saturation alert replayed on real vLLM metrics (T4)

**MODELED replay on MEASURED input.** One Kaggle session (notebook version 2, repository commit `d0ee752`), Tesla T4, Qwen2.5-0.5B-Instruct, vLLM 0.10.2 with the V0 engine. The KV cache was forced to 1,024 blocks (16,384 tokens). The notebook ([`kaggle/t4_kv_scrape.ipynb`](../../kaggle/t4_kv_scrape.ipynb)) ramped concurrency from 1 to 8 over eight phases (prompt 1,536 tokens, 1,024 output tokens), scraped `/metrics` every 15 s, and replayed the repository's `KVCacheWillSaturateIn10m` rule with `scripts/eval_predictive_alerts.py`.

## Capture

- 368 requests completed, 0 request errors, 100 KV samples at a 15 s step (0.41 h of data).
- The engine exposes the gauge as `vllm:gpu_cache_usage_perc`. The capture renames it to `vllm:kv_cache_usage_perc`, the name the rule uses. The source name is recorded in each row's labels and in the manifest.
- KV usage peaked at 0.997.

## Replay result

| Rule | Firings | Confirmed | False alarms | Unknown |
|---|---:|---:|---:|---:|
| `KVCacheWillSaturateIn10m` | 2 | 1 | 0 | 1 |

- Firing 1 was at 1,080 s into the capture, when KV usage was 0.909 and had risen from about 0.58 at 780 s. KV first reached 0.95 at 1,170 s (0.954). **Lead time from this firing to the first sample at or above 0.95: 90 s.**
- Between the firing and the crossing, usage fell to 0.834 before rising again, so the lead time is for this ramp only.
- Firing 2 was at 1,350 s. The capture ended at 1,485 s, before the 10-minute window closed, and usage stayed below 0.95 until then. The outcome is unknown and is counted neither way.

## Limits

- One run, one confirmed firing: this shows the rule evaluates on a real vLLM metric and can fire ahead of saturation. It is not a precision or recall estimate, and 90 s is a single observation.
- The load is a controlled ramp on a T4 with a forced cache cap, not production traffic. Nothing here is B200 evidence.
- The disk and memory predictive rules had no eligible data in this run.
- The raw archive (`t4_kv_scrape.zip`, 13 KB) is not yet committed. The numbers above were read from the Kaggle output of notebook version 2. Commit the archive with its SHA-256 for a fully reproducible record.
