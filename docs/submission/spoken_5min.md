# Ops Pre-flight speaking script

When several teams share a language model server, a slow answer tells you very little about what went wrong. The host might be busy, the model might be waiting for capacity, or another tenant might be sending a burst of requests. Ops Pre-flight brings those observations together so an operator can investigate the problem and check a proposed change before applying it. [docs/RESULTS.md]

For this submission, there is no new B200 serving run. The gateway, fairness and incident drill tests ran on a CPU mock. We do have a historical B200 sweep and a separate record of read-only telemetry from the shared machine. [docs/RESULTS.md] [docs/evidence/gpu_access.md] [docs/evidence/real_telemetry.md]

We start by collecting the signals an operator actually needs. The Fleet view puts host and accelerator activity alongside gateway latency, traffic and incidents. At the gateway, a request can be linked to its trace, including the point where the upstream sends the first token. In the laptop demo, that trace follows synthetic traffic through the gateway to the mock server. The DGX telemetry record shows real host and accelerator readings sent by Prometheus to Grafana Cloud. [docs/console.md] [docs/tracing.md] [docs/evidence/submission_checks.md] [docs/evidence/real_telemetry.md]

Next is proactive operations. The alert rules combine a trend with the current level. For example, a disk filling quickly matters more when it is already close to full. The rule tests feed synthetic trends to Prometheus and check whether the alerts fire when expected. The warning time on a live machine still depends on the workload and the data available to Prometheus. [docs/proactive_ops.md]

When an alert fires, the incident view gives the operator a place to acknowledge it, assign an owner and record how it resolved. In the original hang drill, the latency rule missed the failure because a hung backend produced no successful first-token samples. The availability rules picked up the hang in the re-drill. That example shows how the drill exposed a gap in the signal we were watching. [docs/incident_lifecycle.md] [docs/evidence/drills.md]

Governance is where we test an action. We sent the same offered traffic through the gateway with and without a cap on the flooding tenant. Under the cap, the protected tenant's tail latency fell and the flooding tenant received rejections. The usage report lets the operator see requests, tokens and rejections by tenant. Those measurements describe the CPU mock experiment. [docs/evidence/fairness.md] [docs/evidence/usage.md]

Now for the causal twin. F1 is a CANDIDATE. It fits response curves to the historical sweep, and it still needs confirmation on an independent clean run. F2 uses those curves to advise on a proposed change. Its MODELED backtest had 0 [docs/evidence/f2_backtest.md] missed breaches out of 35 [docs/evidence/f2_backtest.md], with 25 [docs/evidence/f2_backtest.md] false alarms and no PASS verdicts. I would use it to flag changes for review. [docs/f1_fit_report.md] [docs/f1_clean_confirmation_protocol.md] [docs/f2_preflight.md]

The Kaggle T4 form check passed with a leave-one-shape-out median TTFT p95 APE of 7.60%, MODELED on 16/16 valid MEASURED T4 points; B200 accuracy remains unverified. [docs/evidence/t4_validation.md] [docs/evidence/t4_sweep/README.md] At the 3 s SLO the MODELED T4 breach backtest caught 6 breaches, missed 0 and raised 0 false alarms across 16 held-out points; the B200 backtest still had 25 false alarms. [docs/evidence/t4_backtest.md] [docs/evidence/f2_backtest.md]

F3's known-answer check is INCONCLUSIVE: the first modeled replay had no excess latency above the target to assign to either tenant. The preregistered synthetic breach case ranked the flooding tenant first, with a split close to simply counting requests. F4 is a negative result. Its validation procedure found no alarm rule for the onset task, which used formula-generated latency on the fitting portion of the traffic trace. [docs/evidence/f3_known_answer.md] [docs/f4_v2_results.md]

Here is how to read the evidence. MEASURED means something was observed, whether it was the DGX exporter or a timer in a CPU mock drill. SYNTHETIC means we supplied traffic, signals or faults for a controlled test. MODELED means the twin estimated an outcome from its inputs. The distinction matters when someone asks whether a demo result predicts their server's behaviour under real load. [docs/evidence/INDEX.md] [docs/RESULTS.md]

The main limit is independent confirmation under real serving load. The historical sweep is provisional, and the final BurstGPT holdout remained sealed for the forecasting work. The next check is a clean sweep followed by a controlled replay, with the model and evaluation rules fixed in advance. That would tell us which conclusions carry over from the demo to shared serving. [docs/f1_clean_confirmation_protocol.md] [docs/f4_v2_results.md] [docs/RESULTS.md]

## Likely expert questions

### Why is there no new real B200 run?

The shared accelerator was occupied during the documented access window, and the idle gate refused to start the queue. The historical sweep and read-only telemetry are available as separate evidence. [docs/evidence/gpu_access.md] [docs/evidence/real_telemetry.md]

### Why trust F2?

Use it as an advisory alarm. Its historical backtest caught the breaches in that cohort, but it also produced false alarms and never issued an approval, so a clean independent run is still needed. [docs/evidence/f2_backtest.md] [docs/f1_clean_confirmation_protocol.md]

### Why T4?

The Kaggle sweep lets us check whether the curve form fits a separate measured hardware and model setup. It never reached KV saturation, and it cannot confirm B200 serving behaviour. [docs/evidence/t4_sweep/README.md] [docs/evidence/t4_backtest.md]

### Does F3 beat request counting?

This test did not establish that. In the synthetic breach case, F3 identified the flood source, but its split was close to blame in proportion to offered requests. [docs/evidence/f3_known_answer.md]

### Why is F4 a negative result?

The validation procedure found no alarm rule under its stated false-positive budget. The onset evaluation used formula-generated latency, so a measured serving trace would be needed for a hardware conclusion. [docs/f4_v2_results.md]

### What telemetry is live?

The DGX telemetry shown here includes live host and read-only accelerator counters sent to Grafana Cloud. vLLM metrics are not scraped on the DGX in the recorded setup; the serving panels in the laptop demo can instead use mock metrics. [docs/evidence/real_telemetry.md] [monitoring/demo/prometheus.yml]

### How does the CPU mock limit the drills?

It lets us test the route from a fault signal to an alert and an incident record under controlled conditions. It cannot establish token timing, GPU contention behaviour or incident response times for real serving. [docs/evidence/drills.md]

### What would you do with one more week?

I would prioritise an exclusive accelerator slot, run the registered clean sweep, and collect a controlled replay with measured serving latency. I would then check whether the pre-flight and attribution results improve on their baselines and report either outcome. [docs/f1_clean_confirmation_protocol.md] [docs/evidence/f2_backtest.md] [docs/evidence/f3_known_answer.md]

### What is novel here?

The contribution is the workflow that connects what the operator sees to an auditable prediction about a proposed change. The submission demonstrates that integration and includes the cases in which the model gave too many warnings or the forecast could not support an alarm. [docs/RESULTS.md] [docs/f2_preflight.md] [docs/f4_v2_results.md]
