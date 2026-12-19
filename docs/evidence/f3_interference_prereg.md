# F3 interference matrix on B200: preregistration

Written on 18 December 2026, before any B200 coalition measurement existed. Branch `f3-interference-matrix`, not merged.

## Why a new check

The [first B200 known-answer check](f3_b200_known_answer.md) failed. Shapley shares of worst-group excess answer "who created the excess over SLO", and with two tenants they split the joint interaction equally. Incident triage needs "whose load made which tenant slower". The new mode `twinloop.f3_blame.interference` reports `rise_s[victim][aggressor]`: the Shapley share, over the other tenants, of the rise in the victim's TTFT p95 above its solo level. The earlier FAIL stands; this is a different method with its own test.

## Measurement (MEASURED)

`scripts/f3_coalitions.py` on the B200 (Qwen3-32B-FP8, vLLM 0.11.1) through the gateway with no group limits, streaming TTFT. Tenants for 2 s each: AIML 60 req/s, CSE at the flood rate, OPS 10 req/s. All 7 coalitions, floods 100 and 300, 3 repeats, 256 repeated words plus a request id, 128 output tokens. Measured coalition TTFT p95 per tenant is the median of the 3 repeats. Measured `rise_s` uses the same Shapley formula on these medians.

## Model (MODELED)

`interference_replay` on the mechanism fitted from the historical B200 sweep at `1315810` (as in `scripts/f3_b200_known_answer.py`), the same arrivals, prompt 280 tokens, 128 output tokens, targets AIML 3.0 s, CSE 5.0 s, OPS 3.0 s.

## Single verdict

**PASS** only if, at both floods:

1. For victim AIML, the aggressor with the largest rise is the same in the modeled and measured matrices.
2. For victim AIML, the modeled rise from that aggressor is between 0.5 and 2.0 times the measured rise.
3. For victim OPS, the aggressor with the largest rise is the same in both matrices.

**FAIL** otherwise. **INVALID** if any coalition cell has a tenant with under 95% of requests served.

## Diagnostics only

- Modeled against measured solo TTFT p95 per tenant (tests the F1 curves, not F3).
- Full modeled and measured matrices.

## Limitation

Aggressor identity is easy when one tenant floods. Condition 2 is the harder part: it needs the magnitude right within a factor of two.

## Implementation, fixed before the run

Launcher `scripts/dgx_f3_coalitions.sh` (same idle gate as the fairness launcher: 3 samples, at most 2048 MiB and under 30% utilization), runner `scripts/f3_coalitions.py`, scorer `scripts/f3_interference_check.py` (tests in `tests/test_f3_interference_check.py`). Targets AIML 3.0 s, CSE 5.0 s, OPS 3.0 s. If the run's manifest status is not `completed` or any tenant in any coalition cell has under 95% of requests served, the verdict is INVALID and the run is not scored. One scoring run only.
