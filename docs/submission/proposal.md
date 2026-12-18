# Title

Ops Pre-flight for shared large language model serving

## Abstract

Ops Pre-flight combines an observability demo, proactive rules, incident handling, tenant governance and an advisory causal twin. The submission includes **MEASURED** historical accelerator data, CPU mock results, real-vLLM T4 experiments and one live DGX B200 fairness session, **SYNTHETIC** rule fixtures, and **MODELED** predictions. [Submission results](../RESULTS.md) · [Evidence index](../evidence/INDEX.md)

## Problem

Shared accelerator demand can degrade serving latency. The historical sweep records provisional load curves, while the controlled CPU mock fairness experiment shows how a flooding workload can affect a protected tenant. [Historical fit report](../f1_fit_report.md) · [Fairness experiment](../evidence/fairness.md)

## Objectives

- Expose host, accelerator and gateway signals and connect requests to traces. [Telemetry](../evidence/real_telemetry.md) · [Trace verification](../evidence/submission_checks.md)
- Exercise early warning, alert delivery, incident resolution and tenant limits. [Rule evaluation](../proactive_ops.md) · [Drill evidence](../evidence/drills.md) · [Fairness evidence](../evidence/fairness.md)
- Assess advisory pre-flight verdicts, modeled attribution and onset forecasts. [Backtest](../evidence/f2_backtest.md) · [Attribution method](../f3_blame.md) · [Forecast evaluation](../f4_v2_results.md)

## Method

- **MEASURED** Read-only host and accelerator metrics were sent through Prometheus remote write. The historical sweep supplied measured client TTFT to the response-curve fit. [Telemetry evidence](../evidence/real_telemetry.md) · [Historical curve fit](../f1_fit_report.md)
- **SYNTHETIC** Promtool evaluated generated resource trends. The CPU mock exercised the gateway, notifier and tenancy controls on generated traffic and injected faults. The recorded delays and usage values from those mock runs are **MEASURED**. [Rule tests](../proactive_ops.md) · [Drills](../evidence/drills.md) · [Tenant usage](../evidence/usage.md)
- **MODELED** The pre-flight gate uses the locked candidate model to estimate SLO risk. Attribution uses Shapley coalition predictions. Forecast scoring uses formula-generated TTFT on chronological BurstGPT FIT data. [Gate policy](../f2_preflight.md) · [Attribution](../f3_blame.md) · [Forecast protocol](../f4_v2_results.md)

## Results

[Evidence index](../evidence/INDEX.md)

- **MEASURED** The submission records remote-written read-only host and accelerator telemetry. The mock hang initially escaped the TTFT alert and was detected in a re-drill using the availability rules. The tested gateway cap reduced protected-tenant tail latency under CPU mock load. On the real-vLLM T4 run, the cap reduced protected-tenant TTFT while ITL and end-to-end latency rose. On one live DGX B200 session with Qwen3-32B-FP8, the cap lowered protected-tenant end-to-end p95 by 37.2% and 50.3% at two flood levels, while the flooding tenant was served only 8.0% and 5.3% of its offered requests. Repeated three times with distinct prompts (no shared prefix cache), the cap lowered AIML end-to-end p95 by 39.6% to 48.5% at flood 100, 44.4% to 56.1% at flood 150 and 67.9% to 75.2% at flood 300, while the flooding tenant was served only 8.0%, 5.3% and 2.7% of its offered requests (raw logs stay on the DGX). [DGX fairness evidence](../evidence/dgx_fairness.md) · [Distinct-prompt evidence](../evidence/dgx_fairness_distinct.md) · [T4 fairness evidence](../evidence/t4_fairness.md) · [Telemetry](../evidence/real_telemetry.md) · [Drill history](../evidence/drills.md) · [Fairness](../evidence/fairness.md)
- **MODELED** The response-curve gate remains CANDIDATE. The CI gate rejected the deliberately risky proposal. Its historical backtest reported false alarms and zero approval verdicts. [Candidate gate](../../configs/f1_gate_state.json) · [CI evidence](../evidence/submission_checks.md) · [Backtest](../evidence/f2_backtest.md)
- The T4 leave-one-shape-out form check was MODELED on MEASURED TTFT p95. It reached PASS at 7.60% median APE on 16/16 valid points and FAIL at 97.85% in the stress regime with KV forced to 1024 blocks. B200 serving accuracy remains open. [Reference validation](../evidence/t4_validation.md) · [KV stress check](../evidence/t4_review_findings.md#kv-capped-form-check)
- At the 3 s SLO, the reference and KV-capped backtests each scored 16 held-out points. The reference run caught 6, missed 0, gave 0 false alarms and cleared 10 correctly. The KV-capped run caught 11, missed 0, gave 3 false alarms and cleared 2 correctly. The B200 backtest still had 25 false alarms. [Reference backtest](../evidence/t4_backtest.md) · [KV stress backtest](../evidence/t4_review_findings.md#kv-capped-form-check) · [B200 backtest](../evidence/f2_backtest.md)
- **MODELED** The synthetic attribution sanity check ranked the known flood source first when the scenario modeled excess. The shares were close to a request-count baseline. The forecast evaluation found no validation alarm rule. [Reviewed attribution evidence](https://github.com/Benzene071106/internship-/blob/d77663fa60aefe4389a0d3af649417ac97b0e545/docs/evidence/f3_known_answer.md) · [Forecast evidence](../f4_v2_results.md)
- **Current B200 response-curve sweep status: not completed in the submission record.** The one B200 fairness session above is separate; no new response-curve sweep completed. The submission cites a separate historical sweep. [Submission limits](../RESULTS.md#limits) · [Historical fit report](../f1_fit_report.md)

## Limitations

The historical fit uses provisional shared-GPU measurements. The controlled serving drills used a CPU mock. Fairness measurements cover the CPU mock, a separate T4 admission-control experiment, and one DGX B200 session at two flood levels (MEASURED). On the B200 the cap lowered protected-tenant end-to-end p95 by 37.2% and 50.3%, at the cost of serving the flooding tenant only 8.0% and 5.3% of its offered requests. The first B200 session did not cover flood 300; the three distinct-prompt launches did, but their raw logs are not committed. The forecast outcome uses formula-generated TTFT and keeps the sealed BurstGPT holdout outside the reported evaluation. [Fit report](../f1_fit_report.md) · [Drills](../evidence/drills.md) · [Fairness](../evidence/fairness.md) · [Forecast protocol](../f4_v2_results.md)

## Conclusion

The evidence supports the integrated observability and incident workflows and an advisory pre-flight workflow. The response curves still need independent clean confirmation. Forecasting remains a negative result under the reported protocol. [Submission results](../RESULTS.md) · [Clean confirmation protocol](../f1_clean_confirmation_protocol.md) · [Forecast results](../f4_v2_results.md)

## References

- [Submission results and evidence links](../RESULTS.md)
- [Historical F1 fit](../f1_fit_report.md)
- [Predictive alert evidence](../proactive_ops.md)
- [Incident drill evidence](../evidence/drills.md)
- [Pre-flight backtest](../evidence/f2_backtest.md)
- [Tenant fairness and usage](../evidence/fairness.md)
- [Forecast evaluation](../f4_v2_results.md)
