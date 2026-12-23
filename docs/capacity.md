# How much traffic fits on one B200?

**MODELED, not measured.** From F1 v2 (`twin/f1_sim.py`) on Qwen3-32B-FP8, vLLM 0.11.1 and one B200, with random arrivals and one workload at a time. J8 is the first real test of these numbers. Do not promise them to anyone before it.

Highest requests per second for which TTFT p95 stays at or below the target, even for the unluckiest of 16 arrival sequences and at the slow end of the error band:

| Prompt tokens | Output tokens | 1 s | 3 s | 10 s |
|---:|---:|---:|---:|---:|
| 384 | 64 | 12.8 | 14.0 | 16.1 |
| 384 | 256 | 7.9 | 8.0 | 8.0 |
| 384 | 512 | 5.5 | 5.8 | 5.8 |
| 768 | 64 | 4.9 | 7.3 | 9.1 |
| 768 | 256 | 4.5 | 5.0 | 5.0 |
| 768 | 512 | 3.3 | 3.8 | 3.8 |
| 1024 | 64 | 3.0 | 5.7 | 6.6 |
| 1024 | 256 | 2.8 | 4.0 | 4.1 |
| 1024 | 512 | 2.5 | 3.2 | 3.2 |
| 1536 | 64 | 1.5 | 3.5 | 5.1 |
| 1536 | 256 | 1.2 | 2.8 | 3.0 |
| 1536 | 512 | 1.4 | 2.4 | 2.5 |
| 2048 | 64 | 0.7 | 3.7 | 3.9 |
| 2048 | 256 | 0.6 | 2.5 | 2.5 |
| 2048 | 512 | 0.5 | 2.1 | 2.1 |

- **A looser target buys little for long answers.** Going from 3 s to 10 s adds almost nothing at 256 or 512 output tokens. Past that rate the server falls behind and the queue grows without end.
- **A target of 1 s is expensive for long prompts.** At 2,048 prompt tokens it allows about a quarter of the traffic, or less, that 3 s allows.
- Stay clearly below these rates. Real traffic comes in bursts and mixes workloads, which this table does not include.

For another workload: `python -m twin.f1_sim --prompt 1024 --output 256 --slo 3`
