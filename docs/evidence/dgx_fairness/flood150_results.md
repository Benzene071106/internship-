# Fairness results (B200 (DGX))

Offered load 60 req/s per tenant before the flood. CSE offers 150 req/s for both seconds. The backend is a real vLLM server (B200 (DGX)) at http://127.0.0.1:8000. Requests traverse the real gateway. The policy clock starts at 12:00. The gateway enforces the configured group cap and has no priority scheduler. Demand-normalised share is successful completions through drain divided by offered requests (120 AIML, 300 CSE per repeat). Latency is for successful AIML requests. Every request asks for 128 output tokens (EOS ignored) with a prompt of 256 repeated words (about 256-512 tokens).

| Policy | Repeat | AIML p50 ms | AIML p95 ms | AIML p99 ms | AIML success rate | CSE HTTP 429 | AIML served/offered | CSE served/offered |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| baseline | 1 | 6774.300 | 7002.201 | 7014.150 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | 2 | 6731.381 | 6955.883 | 6966.384 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | 3 | 6643.628 | 6867.200 | 6880.142 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | median [min, max] | 6731.381 [6643.628, 6774.300] | 6955.883 [6867.200, 7002.201] | 6966.384 [6880.142, 7014.150] | 1.000 [1.000, 1.000] | 0.000 [0.000, 0.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] |
| burst-cap | 1 | 3274.416 | 3453.051 | 3459.649 | 1.000 | 284.000 | 1.000 | 0.053 |
| burst-cap | 2 | 3278.150 | 3453.778 | 3458.720 | 1.000 | 284.000 | 1.000 | 0.053 |
| burst-cap | 3 | 3286.401 | 3459.312 | 3467.064 | 1.000 | 284.000 | 1.000 | 0.053 |
| burst-cap | median [min, max] | 3278.150 [3274.416, 3286.401] | 3453.778 [3453.051, 3459.312] | 3459.649 [3458.720, 3467.064] | 1.000 [1.000, 1.000] | 284.000 [284.000, 284.000] | 1.000 [1.000, 1.000] | 0.053 [0.053, 0.053] |

Applied gateway group_limits: {'baseline': {}, 'burst-cap': {'CSE': 16}}

## Configurations

No policy

```yaml
name: baseline
rules: []
```

Burst cap

```yaml
name: burst-cap
description: >
  During teaching hours, CSE batch evaluation may keep at most 16 requests in
  flight and is served last; the AI Tutor is served first.
default_priority: 5
rules:
  - match: {tenant: AIML, workload: ai-tutor}
    priority: 10
  - match: {tenant: CSE, workload: batch-eval}
    max_inflight: 16
    priority: 1
    windows: ["09:00-17:00"]
```
