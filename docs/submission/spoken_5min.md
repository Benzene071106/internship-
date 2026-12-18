# Ops Pre-flight speaking script

When several teams share a language model server, a slow answer tells you very little about what went wrong. The host might be busy, the model might be waiting for capacity, or another tenant might be sending a burst of requests. Ops Pre-flight brings those observations together so an operator can investigate the problem and check a proposed change before applying it. [docs/RESULTS.md]

For this submission, the only new B200 serving run is one fairness session. The gateway and incident drill tests ran on a CPU mock. We do have a historical B200 sweep and a separate record of read-only telemetry from the shared machine. [docs/RESULTS.md] [docs/evidence/gpu_access.md] [docs/evidence/real_telemetry.md]

We start by collecting the signals an operator actually needs. The Fleet view puts host and accelerator activity alongside gateway latency, traffic and incidents. At the gateway, a request can be linked to its trace, including the point where the upstream sends the first token. In the laptop demo, that trace follows synthetic traffic through the gateway to the mock server. The DGX telemetry record shows real host and accelerator readings sent by Prometheus to Grafana Cloud. [docs/console.md] [docs/tracing.md] [docs/evidence/submission_checks.md] [docs/evidence/real_telemetry.md]

Next, predictive alerts combine the trend with the current level. A disk that is filling quickly warrants more attention when it is already close to full. Prometheus rule tests use synthetic resource trends. Live warning time depends on the workload and scrape coverage. On a real vLLM metric from a T4 with the cache capped, the cache rule fired once ahead of saturation, with a 90 second lead and no false alarms, which is one observation and not a rate. [docs/proactive_ops.md] [docs/evidence/t4_kv_scrape.md]

When an alert fires, the incident view gives the operator a place to acknowledge it, assign an owner and record how it resolved. In the original hang drill, the latency rule missed the failure because a hung backend produced no successful first-token samples. The availability rules picked up the hang in the re-drill. That example shows how the drill exposed a gap in the signal we were watching. [docs/incident_lifecycle.md] [docs/evidence/drills.md]

The CPU mock showed lower protected-tenant tail latency. [docs/evidence/fairness.md] On real vLLM, MEASURED T4 results showed AIML p95 time to first token fall from about half to two-thirds of a second at baseline to about sixty-five milliseconds with the cap. Inter-token and end-to-end latency rose. End-to-end p95 rose by 10.6% and 34.0% at the lower floods and 77.9% at the highest flood. The cause is unknown. On the DGX B200, one MEASURED session with longer requests, the cap lowered protected-tenant end-to-end p95 by 37.2% and 50.3% at two flood levels. The flooding tenant was served only 8.0% and 5.3% of what it offered, so this is a trade and not a free gain. Repeated three times with distinct prompts, the fall was between 40 and 49 percent at the lowest flood and between 68 and 75 percent at the highest. [docs/evidence/t4_fairness.md] [docs/evidence/dgx_fairness.md] [docs/evidence/dgx_fairness_distinct.md]

Now for the causal twin. F1 is a CANDIDATE. It fits response curves to the historical sweep, and it still needs confirmation on an independent clean run. F2 uses those curves to advise on a proposed change. Its MODELED backtest had 0 [docs/evidence/f2_backtest.md] missed breaches out of 35 [docs/evidence/f2_backtest.md], with 25 [docs/evidence/f2_backtest.md] false alarms and no PASS verdicts. I would use it to flag changes for review. [docs/f1_fit_report.md] [docs/f1_clean_confirmation_protocol.md] [docs/f2_preflight.md]

The T4 leave-one-shape-out form check was MODELED on MEASURED TTFT p95. It reached PASS at 7.60% median APE on 16/16 valid points and FAIL at 97.85% in the stress regime with KV forced to 1024 blocks. B200 serving accuracy remains open. [docs/evidence/t4_validation.md] [docs/evidence/t4_review_findings.md] At the 3 s SLO, the reference and KV-capped backtests each scored 16 held-out points. The reference run caught 6, missed 0, gave 0 false alarms and cleared 10 correctly. The KV-capped run caught 11, missed 0, gave 3 false alarms and cleared 2 correctly. [docs/evidence/t4_backtest.md] [docs/evidence/t4_review_findings.md]

F3's known-answer check is INCONCLUSIVE: the first modeled replay had no excess latency above the target to assign to either tenant. The preregistered synthetic breach case ranked the flooding tenant first, with a split close to simply counting requests. F4 is a negative result. Its validation procedure found no alarm rule for the onset task, which used formula-generated latency on the fitting portion of the traffic trace. [docs/evidence/f3_known_answer.md] [docs/f4_v2_results.md]

MEASURED means observed. SYNTHETIC describes controlled inputs and faults. MODELED describes the twin's estimates. Those labels tell you which claims still need live validation. [docs/evidence/INDEX.md] [docs/RESULTS.md]

The main limit is independent confirmation under real serving load. The historical sweep is provisional, and the final BurstGPT holdout remained sealed for the forecasting work. The next check is a clean sweep followed by a controlled replay, with the model and evaluation rules fixed in advance. That would tell us which conclusions carry over from the demo to shared serving. [docs/f1_clean_confirmation_protocol.md] [docs/f4_v2_results.md] [docs/RESULTS.md]

## Likely expert questions

### Why only one new real B200 run?

The shared accelerator was occupied during the earlier documented access window, and the idle gate refused to start the queue. When it was idle on 17 December, the gate passed and the fairness session ran. The historical sweep and read-only telemetry are separate evidence. [docs/evidence/gpu_access.md] [docs/evidence/real_telemetry.md]

### Why trust F2?

Use it as an advisory alarm. Its historical backtest caught the breaches in that cohort, but it also produced false alarms and never issued an approval, so a clean independent run is still needed. [docs/evidence/f2_backtest.md] [docs/f1_clean_confirmation_protocol.md]

### Why T4?

The T4 runs test the same curve form in two regimes. The reference sweep had a 7.60% median APE and PASS. With KV forced to 1024 blocks, median APE rose to 97.85% and the verdict was FAIL. At the 3 s SLO the stress test caught 11, missed 0, raised 3 false alarms and cleared 2 across 16 held-out points. B200 serving behaviour still needs independent confirmation. [docs/evidence/t4_validation.md] [docs/evidence/t4_review_findings.md]

### Does F3 beat request counting?

This test did not establish that. In the synthetic breach case, F3 identified the flood source, but its split was close to blame in proportion to offered requests. [docs/evidence/f3_known_answer.md]

### Why is F4 a negative result?

The validation procedure found no alarm rule under its stated false-positive budget. The onset evaluation used formula-generated latency, so a measured serving trace would be needed for a hardware conclusion. [docs/f4_v2_results.md]

### Can a tenant fake its identity?

Yes in this build. The gateway reads the tenant from a request header that is not authenticated, so the caps, budgets and fairness results assume trusted callers. The hardening roadmap puts authenticated identity first. [docs/known_limits.md] [docs/roadmap_hardening.md]

### What telemetry is live?

The DGX telemetry shown here includes live host and read-only accelerator counters sent to Grafana Cloud. vLLM metrics are not scraped on the DGX in the recorded setup; the serving panels in the laptop demo can instead use mock metrics. [docs/evidence/real_telemetry.md] [monitoring/demo/prometheus.yml]

### How does the CPU mock limit the drills?

It lets us test the route from a fault signal to an alert and an incident record under controlled conditions. It cannot establish token timing, GPU contention behaviour or incident response times for real serving. [docs/evidence/drills.md]

### What would you do with one more week?

I would prioritise an exclusive accelerator slot, run the registered clean sweep, and collect a controlled replay with measured serving latency. I would then check whether the pre-flight and attribution results improve on their baselines and report either outcome. [docs/f1_clean_confirmation_protocol.md] [docs/evidence/f2_backtest.md] [docs/evidence/f3_known_answer.md]

### What is novel here?

The contribution is the workflow that connects what the operator sees to an auditable prediction about a proposed change. The submission demonstrates that integration and includes the cases in which the model gave too many warnings or the forecast could not support an alarm. [docs/RESULTS.md] [docs/f2_preflight.md] [docs/f4_v2_results.md]
