# Fairness results (mock backend, CPU)

Offered load 60 req/s per tenant before the flood. CSE offers 300 req/s for both seconds. The mock has 120 ms latency and 32 backend slots. Requests traverse the real gateway. The policy clock starts at 12:00. The gateway enforces the configured group cap and has no priority scheduler. Demand-normalised share is successful completions through drain divided by offered requests (120 AIML, 600 CSE per repeat). Latency is for successful AIML requests.

| Policy | Repeat | AIML p50 ms | AIML p95 ms | AIML p99 ms | AIML success rate | CSE HTTP 429 | AIML served/offered | CSE served/offered |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| baseline | 1 | 688.019 | 1066.991 | 1088.785 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | 2 | 481.608 | 818.527 | 874.542 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | 3 | 471.652 | 799.285 | 824.846 | 1.000 | 0.000 | 1.000 | 1.000 |
| baseline | median [min, max] | 481.608 [471.652, 688.019] | 818.527 [799.285, 1066.991] | 874.542 [824.846, 1088.785] | 1.000 [1.000, 1.000] | 0.000 [0.000, 0.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] |
| burst-cap | 1 | 123.203 | 133.894 | 143.842 | 1.000 | 343.000 | 1.000 | 0.428 |
| burst-cap | 2 | 123.069 | 132.826 | 138.584 | 1.000 | 342.000 | 1.000 | 0.430 |
| burst-cap | 3 | 123.208 | 125.840 | 131.386 | 1.000 | 341.000 | 1.000 | 0.432 |
| burst-cap | median [min, max] | 123.203 [123.069, 123.208] | 132.826 [125.840, 133.894] | 138.584 [131.386, 143.842] | 1.000 [1.000, 1.000] | 342.000 [341.000, 343.000] | 1.000 [1.000, 1.000] | 0.430 [0.428, 0.432] |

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

## Earlier harness-only comparison (mock backend, CPU)

The earlier harness applied priority and admission control in its own scheduler and sent requests straight to the mock. These medians are separate from the routed gateway experiment.

| Configuration | AIML p50 (ms) | AIML p95 (ms) | AIML req/s in the 2 s window |
|---|---:|---:|---:|
| Baseline | 494.701 | 841.491 | 41.000 |
| Harness burst cap and priority | 123.172 | 124.752 | 56.500 |

*Footnote: The historical full-drain Jain index was 0.692 in both configurations.*
