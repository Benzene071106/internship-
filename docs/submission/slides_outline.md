# Industry presentation outline

## Collect serving signals

- **Claim** — The historical sweep provides client latency measurements for later model fitting.
- **Evidence** — [Historical fit report](../f1_fit_report.md)
- **Evidence label** — MEASURED
- **Speaker notes** — Call the shared-GPU sweep provisional. Show the separate [read-only telemetry record](../evidence/real_telemetry.md) if asked about live host and accelerator data.

## Fit a response curve

- **Claim** — The locked chunk-log-queue response curve remains a CANDIDATE.
- **Evidence** — [Gate state](../../configs/f1_gate_state.json) · [Confirmation protocol](../f1_clean_confirmation_protocol.md)
- **Evidence label** — MODELED
- **Speaker notes** — Explain that candidate selection uses the historical sweep and clean independent confirmation remains open. The T4 leave-one-shape-out form check was MODELED on MEASURED TTFT p95. It reached PASS at 7.60% median APE on 16/16 valid points and FAIL at 97.85% in the stress regime with KV forced to 1024 blocks. B200 serving accuracy remains open. [Reference validation](../evidence/t4_validation.md) · [KV stress check](../evidence/t4_review_findings.md#kv-capped-form-check)

## Describe the workload

- **Claim** — The repeatable fairness workload sends a synthetic tenant flood through the demo gateway.
- **Evidence** — [Fairness methodology](../evidence/fairness.md)
- **Evidence label** — SYNTHETIC
- **Speaker notes** — Identify the protected tenant and the competing workload. The backend is a CPU mock.

## Simulate a proposed change

- **Claim** — The pre-flight gate rejected a risky proposal when the upper latency estimate exceeded its objective.
- **Evidence** — [Gate reproduction and CI record](../evidence/submission_checks.md)
- **Evidence label** — MODELED
- **Speaker notes** — Show the proposal and explain what pushed the verdict to RISKY. At the 3 s SLO, the reference and KV-capped backtests each scored 16 held-out points. The reference run caught 6, missed 0, gave 0 false alarms and cleared 10 correctly. The KV-capped run caught 11, missed 0, gave 3 false alarms and cleared 2 correctly. The B200 backtest still had 25 false alarms. [Reference backtest](../evidence/t4_backtest.md) · [KV stress backtest](../evidence/t4_review_findings.md#kv-capped-form-check) · [B200 backtest](../evidence/f2_backtest.md)

## Replay with a tenant cap

- **Claim** — The real-vLLM T4 burst cap reduced protected-tenant TTFT while ITL and end-to-end latency rose.
- **Evidence** — [T4 fairness](../evidence/t4_fairness.md) · [Separate CPU mock results](../evidence/fairness.md)
- **Evidence label** — MEASURED
- **Speaker notes** — Show the TTFT and end-to-end trade-off alongside rejections. Use the MEASURED T4 numbers: AIML TTFT p95 fell to about 65 ms, while end-to-end p95 rose 10.6%, 34.0% and 77.9% at floods 100, 150 and 300. The cause of the rise is unknown. On the DGX B200 (one MEASURED session, 128-token requests) the cap lowered AIML end-to-end p95 by 37.2% and 50.3% at floods 100 and 150, while serving the flooding tenant only 8.0% and 5.3% of its requests ([DGX fairness](../evidence/dgx_fairness.md)). With distinct prompts, over three launches, the fall was 39.6% to 48.5%, 44.4% to 56.1% and 67.9% to 75.2% at floods 100, 150 and 300 ([distinct prompts](../evidence/dgx_fairness_distinct.md)). The older tail-latency improvement was measured on the CPU mock only.

## Validate a failure path

- **Claim** — The availability rules detected the mock backend hang during the re-drill.
- **Evidence** — [Incident drill report](../evidence/drills.md) · [Raw timestamps](../evidence/drills.json)
- **Evidence label** — MEASURED
- **Speaker notes** — Trace the path from the fault signal to notification and resolution. Explain why the original latency rule missed the hang.

## Report tenant usage

- **Claim** — The usage report groups requests, tokens and rejections by tenant across the mock experiments.
- **Evidence** — [Usage evidence](../evidence/usage.md)
- **Evidence label** — MEASURED
- **Speaker notes** — Use the report to show the effect of admission limits on each tenant.

## Report telemetry and alert evidence

- **Claim** — Prometheus rule tests demonstrate predictive warning behavior on generated resource trends.
- **Evidence** — [Predictive alert tests and lead times](../proactive_ops.md)
- **Evidence label** — SYNTHETIC
- **Speaker notes** — Separate the test lead times from the [MEASURED host and accelerator counters](../evidence/real_telemetry.md). One MODELED replay on a MEASURED T4 KV-cache metric fired ahead of saturation with a 90 s lead and no false alarms; it is one observation, not a rate ([KV scrape replay](../evidence/t4_kv_scrape.md)).

## Limits and unresolved questions

- **Claim** — The submission supports advisory use with explicit validation limits. The only new B200 serving run is one fairness session, and the gateway and incident experiments used a CPU mock. Fairness was measured on the CPU mock, on T4, and in one DGX B200 session at two flood levels. F1 is a CANDIDATE. F2 had [0](../evidence/f2_backtest.md) missed breaches out of [35](../evidence/f2_backtest.md), with [25](../evidence/f2_backtest.md) false alarms and no PASS verdicts. F3 is inconclusive on the original known-answer check. F4 is a negative result.
- **Evidence** — [Submission limits](../RESULTS.md#limits) · [F1 gate](../../configs/f1_gate_state.json) · [F2 backtest](../evidence/f2_backtest.md) · [F3 evidence](../evidence/f3_known_answer.md) · [F4 evaluation](../f4_v2_results.md)
- **Evidence label** — MODELED
- **Speaker notes** — The twin verdicts are MODELED and the drill timings are MEASURED on a CPU mock. End with the need for clean independent confirmation.
