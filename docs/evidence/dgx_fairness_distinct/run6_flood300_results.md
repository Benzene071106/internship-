# Fairness results (B200 (DGX))

Offered load 60 req/s per tenant before the flood. CSE offers 300 req/s for both seconds. The backend is a real vLLM server (B200 (DGX)) at http://127.0.0.1:8000. Requests traverse the real gateway. The policy clock starts at 12:00. The gateway enforces the configured group cap and has no priority scheduler. Demand-normalised share is successful completions through drain divided by offered requests (120 AIML, 600 CSE per repeat). Latency is for successful AIML requests. Every request asks for 128 output tokens (EOS ignored) with a prompt of 256 repeated words (about 256-512 tokens). Each prompt starts with a unique random request id, so prompts share no cached prefix.

| Policy | Repeat | AIML p50 ms | AIML p95 ms | AIML p99 ms | AIML success rate | CSE HTTP 429 | AIML served/offered | CSE served/offered |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| baseline | 1 | 18692.861 | 21461.002 | 21512.710 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | 2 | 18427.082 | 21194.073 | 21245.857 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | 3 | 18699.050 | 21461.084 | 21512.365 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | median [min, max] | 18692.861 [18427.082, 18699.050] | 21461.002 [21194.073, 21461.084] | 21512.365 [21245.857, 21512.710] | 1.000 [1.000, 1.000] | 0.000 [0.000, 0.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] |
| burst-cap | 1 | 6044.482 | 6893.088 | 6963.876 | 1.000 | 584.000 | 1.000 | 0.027 |
| burst-cap | 2 | 6044.368 | 6893.161 | 6963.896 | 1.000 | 584.000 | 1.000 | 0.027 |
| burst-cap | 3 | 5896.063 | 6750.649 | 6799.809 | 1.000 | 584.000 | 1.000 | 0.027 |
| burst-cap | median [min, max] | 6044.368 [5896.063, 6044.482] | 6893.088 [6750.649, 6893.161] | 6963.876 [6799.809, 6963.896] | 1.000 [1.000, 1.000] | 584.000 [584.000, 584.000] | 1.000 [1.000, 1.000] | 0.027 [0.027, 0.027] |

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
