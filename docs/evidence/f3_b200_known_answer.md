# F3 known-answer check on the B200 fairness flood: result

**Verdict: FAIL** under the [preregistered rule](f3_b200_known_answer_prereg.md), run once on 18 December 2026. F3 output is MODELED. The known answer is MEASURED.

Mechanism `mech-14a40585db`, fitted on the historical B200 sweep at `1315810`. Command: `python scripts/f3_b200_known_answer.py`. [Raw output](f3_b200_known_answer.json)

## Primary check (AIML 3.0 s, CSE 5.0 s TTFT p95 targets, 280:128)

| Flood | Status | Confidence | Modeled excess s | AIML share s | CSE share s | CSE share of requests |
|---:|---|---|---:|---:|---:|---:|
| 100 | MODELED | OK | 2.51 | 1.81 | 0.70 | 0.625 |
| 150 | MODELED | OK | 2.25 | 1.47 | 0.78 | 0.714 |
| 300 | MODELED | LOW_CONFIDENCE | 5.01 | 2.50 | 2.51 | 0.833 |

At floods 100 and 150, F3 blamed AIML more than CSE, the tenant whose cap removed 39.6-75.2% of AIML's p95 on the real B200. At flood 300 the shares were nearly tied and the ranking changed under the ±10% load perturbation.

## Diagnostics (no effect on the verdict)

| Variant | Flood 100 AIML / CSE s | Flood 150 AIML / CSE s | Flood 300 AIML / CSE s |
|---|---|---|---|
| Symmetric 3.0 s targets | 0.84 / 1.68 | 0.78 / 2.08 | 1.50 / 3.51 |
| Prompt 512 tokens | 2.23 / 1.88 | 1.43 / 2.36 | 3.39 / 7.13 |

With symmetric targets, CSE was blamed at every flood, but its share stayed close to its share of requests. The ranking depends on the SLO targets and the prompt-length assumption. F3 scores the worst group's excess, so a tenant whose own tight target is breached absorbs blame even when another tenant's load causes the slowdown.

## What this means

F3 is not validated for causal blame. The preregistered check failed on real B200 curves, and the diagnostics show its answer flips with target choice. Use F3 shares only as a modeled description, not as an incident cause.
