# Fairness results (B200 (DGX))

Offered load 60 req/s per tenant before the flood. CSE offers 100 req/s for both seconds. The backend is a real vLLM server (B200 (DGX)) at http://127.0.0.1:8000. Requests traverse the real gateway. The policy clock starts at 12:00. The gateway enforces the configured group cap and has no priority scheduler. Demand-normalised share is successful completions through drain divided by offered requests (120 AIML, 200 CSE per repeat). Latency is for successful AIML requests. Every request asks for 128 output tokens (EOS ignored) with a prompt of 256 repeated words (about 256-512 tokens).

| Policy | Repeat | AIML p50 ms | AIML p95 ms | AIML p99 ms | AIML success rate | CSE HTTP 429 | AIML served/offered | CSE served/offered |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| baseline | 1 | 5355.972 | 5515.256 | 5527.809 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | 2 | 5300.662 | 5508.467 | 5520.358 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | 3 | 5237.255 | 5449.084 | 5462.147 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | median [min, max] | 5300.662 [5237.255, 5355.972] | 5508.467 [5449.084, 5515.256] | 5520.358 [5462.147, 5527.809] | 1.000 [1.000, 1.000] | 0.000 [0.000, 0.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] |
| burst-cap | 1 | 3274.909 | 3452.389 | 3460.770 | 1.000 | 184.000 | 1.000 | 0.080 |
| burst-cap | 2 | 3281.323 | 3458.902 | 3467.762 | 1.000 | 184.000 | 1.000 | 0.080 |
| burst-cap | 3 | 3285.659 | 3464.951 | 3471.952 | 1.000 | 184.000 | 1.000 | 0.080 |
| burst-cap | median [min, max] | 3281.323 [3274.909, 3285.659] | 3458.902 [3452.389, 3464.951] | 3467.762 [3460.770, 3471.952] | 1.000 [1.000, 1.000] | 184.000 [184.000, 184.000] | 1.000 [1.000, 1.000] | 0.080 [0.080, 0.080] |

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
