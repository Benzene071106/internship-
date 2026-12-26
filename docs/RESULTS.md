# Track Five submission results

The platform combines serving observability, proactive operations, incident management, and tenant governance. The causal twin supports predictions and counterfactual analysis. The evidence below distinguishes CPU measurements, synthetic tests, and estimates derived from a historical sweep.

## Unified observability

- The Fleet Grafana dashboard has [29 panels](../monitoring/demo/dashboards/fleet.json#panel-count) across [6 rows](../monitoring/demo/dashboards/fleet.json#row-count), with row entries counted separately, under a status strip that answers "is anything wrong right now?". It covers hosts, the GPU tier, serving SLOs, proactive alerts and incidents, tenant governance, and a Loki log view of the gateway, notifier and mock backend. Dashed projections reuse the predictive alerts' trend maths, SLO lines come from `configs/slos.yaml`, and missing exporters show as not connected rather than healthy.
- **Real telemetry.** The DGX streams host metrics and read-only B200 NVML counters to Grafana Cloud with Prometheus remote_write, where the same dashboard reads them live: for example [474.926](evidence/real_telemetry.md) W, [43.0](evidence/real_telemetry.md) °C and [98.0](evidence/real_telemetry.md)% utilisation from another user's job on the shared card. After the write token was fixed, [35740](evidence/real_telemetry.md) samples were delivered in a minute with no new failures. [Real telemetry record](evidence/real_telemetry.md)
- The **Ops Console** puts status, fleet and GPU telemetry, serving SLOs, the causal twin, alerts and tenants on one page, labelling every card live, model, synthetic or not connected. [Console](console.md)

- The gateway links request logs to OpenTelemetry spans, propagates W3C trace context, and records the first-token event. OTLP export was verified against a local receiver with the mock backend. [Tracing design](tracing.md) · [OTLP verification](evidence/submission_checks.md)
- The NVML exporter exposes GPU resource and health metrics. The Compose demo provisions node_exporter for host metrics, with mock vLLM and the gateway scraped alongside it. The laptop demo supplies no GPU telemetry. [NVML exporter](../exporter/nvml_exporter.py) · [Prometheus targets](../monitoring/demo/prometheus.yml)

## Proactive operations

Predictive alerts use Prometheus trends with current-level guards. The lead times below come from synthetic series tested by promtool. [Rule and test protocol](proactive_ops.md)

| Signal | Observed in promtool test |
|---|---|
| Disk filling | At least [3 h 05 min](proactive_ops.md) of lead time |
| Memory exhaustion | At least [28 min](proactive_ops.md) of lead time |
| KV-cache saturation | Approximately [7.5 min](proactive_ops.md) of lead time |
| Growing request queue | Silent at [4 min](proactive_ops.md), firing by [12 min](proactive_ops.md) |

| Replay evidence | Verdict |
|---|---|
| **MODELED-on-MEASURED.** Predictive rules replayed over [26.0 h](evidence/predictive_real.md) of DGX host and NVML telemetry. | **INCONCLUSIVE.** No firings, no lead-time claim, and no vLLM scrape to verify the KV rule. [Replay record](evidence/predictive_real.md) |

The F2 CI gate failed the [deliberately risky proposal](https://github.com/Benzene071106/internship-/pull/73). Its modeled upper bound was [5.054 s](evidence/submission_checks.md) against the [3.0 s](../configs/slos.yaml) TTFT p95 SLO. [Reproduction and CI run](evidence/submission_checks.md) · [Gate policy](f2_preflight.md)

## Incident management

Operators can acknowledge, assign and resolve incidents. Unacknowledged incidents escalate. Resolution writes a factual timeline to a Markdown postmortem. The notifier exports MTTA, MTTR and open-incident metrics. [Incident lifecycle](../incidents/notify.py)

**Mock backend, CPU.** Prometheus scraped and evaluated every [15 s](evidence/drills.md). Backend-down, errors and hang are detected by the **production** availability rules, unchanged; the hang drill uses the production [600 s](evidence/drills.md) gateway timeout. Latency, tenant-flood and exporter-down use drill rules. Times are seconds after fault injection: *condition true* is when the alert expression first held, *paged* is when the incident notification was delivered (including each production rule's one-minute hold), *resolved* is incident resolution.

| Fault | Rules | Result | Alert | Condition true | Paged | Resolved |
|---|---|---|---|---:|---:|---:|
| Backend down | production | FIRED | GatewayServerErrors | [19.6](evidence/drills.md) | [79.6](evidence/drills.md) | [184.7](evidence/drills.md) |
| Upstream errors | production | FIRED | GatewayServerErrors | [32.9](evidence/drills.md) | [92.9](evidence/drills.md) | [182.9](evidence/drills.md) |
| Hang | production | FIRED | GatewayStalled | [19.0](evidence/drills.md) | [79.0](evidence/drills.md) | [94.0](evidence/drills.md) |
| Latency | drill | FIRED | GatewayTTFTBurn | [16.4](evidence/drills.md) | [16.4](evidence/drills.md) | [31.4](evidence/drills.md) |
| Tenant flood | drill | FIRED | DrillFault | [20.1](evidence/drills.md) | [20.1](evidence/drills.md) | [35.1](evidence/drills.md) |
| Exporter down | drill | FIRED | DrillFault | [22.5](evidence/drills.md) | [22.6](evidence/drills.md) | [37.6](evidence/drills.md) |

**What the drills changed.** The first real-signal run missed the hang after [65 s](evidence/drills.md): the gateway had returned [168](evidence/drills.md) HTTP 504s, the TTFT burn rule had no successful samples, and production had no availability alert. With the production timeout, a hung backend would not have produced a timeout error for ten minutes. The fix added a 5xx-only error counter and two production rules, `GatewayServerErrors` and `GatewayStalled` ([rules](../monitoring/rules/availability.yml), promtool-tested). In the re-run the hang pages at [79.0](evidence/drills.md) seconds. [Drill report](evidence/drills.md) · [Raw timestamps](evidence/drills.json)

## Resource governance

The gateway enforces a daily token budget per group. Exhausted budgets return [HTTP 429](../gateway/app.py) with `Retry-After`. The fairness experiment used a separate CSE inflight cap derived from the burst-cap policy. The gateway has no priority scheduler. [Gateway implementation](../gateway/app.py) · [Fairness method](evidence/fairness.md)

**MEASURED.** The CPU-mock rows show repeat medians through the real gateway. The separate real-vLLM T4 rows use client repeat medians and pooled gateway percentiles. Demand-normalised share is successful completions divided by offered requests.

| Metric | Baseline | Burst cap |
|---|---:|---:|
| Protected AIML p50 latency (ms) | [481.608](evidence/fairness.md) | [123.203](evidence/fairness.md) |
| Protected AIML p95 latency (ms) | [818.527](evidence/fairness.md) | [132.826](evidence/fairness.md) |
| Protected AIML p99 latency (ms) | [874.542](evidence/fairness.md) | [138.584](evidence/fairness.md) |
| Protected AIML success / served-to-offered | [1.000](evidence/fairness.md) | [1.000](evidence/fairness.md) |
| Flooding CSE rejections | [0](evidence/fairness.md) | [342](evidence/fairness.md) |
| Flooding CSE served-to-offered | [1.000](evidence/fairness.md) | [0.430](evidence/fairness.md) |
| Real vLLM, T4: AIML client p50 latency (ms) | [963.943](evidence/t4_fairness.md) | [1315.203](evidence/t4_fairness.md) |
| Real vLLM, T4: AIML client p95 latency (ms) | [1256.450](evidence/t4_fairness.md) | [2179.449](evidence/t4_fairness.md) |
| Real vLLM, T4: AIML client p99 latency (ms) | [1288.876](evidence/t4_fairness.md) | [2249.918](evidence/t4_fairness.md) |
| Real vLLM, T4: CSE rejections per repeat (median) | [0](evidence/t4_fairness.md) | [584](evidence/t4_fairness.md) |
| Real vLLM, T4: CSE served-to-offered | [1.000](evidence/t4_fairness.md) | [0.027](evidence/t4_fairness.md) |
| Real vLLM, T4: AIML gateway TTFT p95 (s) | [0.671](evidence/t4_fairness.md) | [0.069](evidence/t4_fairness.md) |
| Real vLLM, T4: AIML gateway inter-token latency p50 (s) | [0.194](evidence/t4_fairness.md) | [0.418](evidence/t4_fairness.md) |
| Real vLLM, T4: AIML gateway end-to-end p95 (s) | [1.229](evidence/t4_fairness.md) | [2.186](evidence/t4_fairness.md) |

On the real-vLLM T4 runs (**MEASURED**), the burst cap cut AIML TTFT p95 from a baseline range of [0.501](evidence/t4_fairness.md)–[0.671](evidence/t4_fairness.md) s to a capped range of [0.065](evidence/t4_fairness.md)–[0.069](evidence/t4_fairness.md) s. Inter-token and end-to-end latency rose. End-to-end p95 rose by [10.6%](evidence/t4_fairness.md) and [34.0%](evidence/t4_fairness.md) at the two lower floods and by [77.9%](evidence/t4_fairness.md) at the highest flood. The cause is unknown. On the DGX B200 (**MEASURED**, one session, Qwen3-32B-FP8, long decodes), the burst cap lowered AIML end-to-end p95 from [5508.467](evidence/dgx_fairness.md) to [3458.902](evidence/dgx_fairness.md) ms at the lower flood and from [6955.883](evidence/dgx_fairness.md) to [3453.778](evidence/dgx_fairness.md) ms at the higher flood, a fall of [37.2%](evidence/dgx_fairness.md) and [50.3%](evidence/dgx_fairness.md). The flooding tenant was served only [0.080](evidence/dgx_fairness.md) and [0.053](evidence/dgx_fairness.md) of its offered requests. [T4 fairness evidence](evidence/t4_fairness.md) · [DGX B200 fairness evidence](evidence/dgx_fairness.md)

Repeating the B200 fairness run with distinct prompts (**MEASURED**, three launches, three flood levels) lowered AIML end-to-end p95 by [39.6%](evidence/dgx_fairness_distinct.md) to [48.5%](evidence/dgx_fairness_distinct.md) at the lowest flood, by [44.4%](evidence/dgx_fairness_distinct.md) to [56.1%](evidence/dgx_fairness_distinct.md) at the middle flood and by [67.9%](evidence/dgx_fairness_distinct.md) to [75.2%](evidence/dgx_fairness_distinct.md) at the highest flood. The flooding tenant was served only [0.080](evidence/dgx_fairness_distinct.md), [0.053](evidence/dgx_fairness_distinct.md) and [0.027](evidence/dgx_fairness_distinct.md) of its offered requests. The raw archives are committed with checksums. [Distinct-prompt evidence](evidence/dgx_fairness_distinct.md)

The daily usage export aggregates requests, tokens and rejections by tenant across both experiment arms. [Committed mock usage report](evidence/usage.md)

## Twin features

| Feature | Result |
|---|---|
| F1 response curves | **PASS on a clean B200 confirmation, one GPU, model and configuration.** The frozen chunk-log-queue model, scored once with no refitting on three new shapes, had [15.38%](evidence/f1_clean_confirmation.md) pooled and [12.67%](evidence/f1_clean_confirmation.md) knee-region median TTFT p95 APE, against a bar of [30%](evidence/f1_clean_confirmation.md). It over-predicts at the lightest and heaviest loads, with some cells far off. [Result and every cell](evidence/f1_clean_confirmation.md) · [Confirmation protocol](f1_clean_confirmation_protocol.md) · [Historical lock](../configs/f1_deployment_lock.json) |
| F1 on T4 (form check) | **MODELED on MEASURED input.** Refitting the same model form on a separate Kaggle T4 sweep of a 0.5B model gave [7.60%](evidence/t4_validation.md) median TTFT p95 APE under leave-one-shape-out, verdict PASS. This checks the model form on different hardware only: parameters are refit on T4, no point reaches KV saturation, and it says nothing about B200 accuracy. [Provenance](evidence/t4_sweep/README.md) |
| F2 on T4 (breach calls) | **MODELED vs MEASURED, T4 only.** Scoring the held-out T4 predictions as breach calls at the [3](evidence/t4_backtest.md) s TTFT SLO gave [6](evidence/t4_backtest.md) caught, [0](evidence/t4_backtest.md) missed and [0](evidence/t4_backtest.md) false alarms across [16](evidence/t4_backtest.md) points. The sweep is easy (TTFT grows with concurrency, no KV saturation), so this does not offset the B200 backtest below. [T4 backtest](evidence/t4_backtest.md) |
| F2 pre-flight | **PASS**, **RISKY**, **BLOCK**, or **UNKNOWN**, with reasons and an audit record. CI fails RISKY and BLOCK, and the Ops Console answers "what if?" interactively with the same code. A CANDIDATE validation gate can leave a verdict UNKNOWN. [Verdict definitions](f2_preflight.md) · [Console](console.md) |
| F2 backtest | Judged on held-out B200 shapes against measured results: [0](evidence/f2_backtest.md) missed breaches out of [35](evidence/f2_backtest.md) real ones, but [25](evidence/f2_backtest.md) false alarms and no PASS verdicts at all. Out of sample, F2 is a safe alarm, not yet an approver. [Backtest](evidence/f2_backtest.md) |
| F1 second B200 confirmation | **PASS**, preregistered and scored once on five more unseen shapes: median TTFT p95 error [21.24%](evidence/f1_f2_b200_retests.md) against a bar of [30%](evidence/f1_f2_b200_retests.md). [Every cell](evidence/f1_f2_b200_retests.md) |
| F2 calibrated bound on the B200 | **FAIL, twice.** Preregistered and scored once each. v1 covered [21](evidence/f1_f2_b200_retests.md) and v2 [22](evidence/f1_f2_b200_retests.md) of [25](evidence/f1_f2_b200_retests.md) unseen cells, against a bar of [23](evidence/f1_f2_b200_retests.md). v2 approved no change that breached its target; v1 approved nothing at all. v3 is [preregistered](evidence/f2_v3_prereg.md) and has not run. [Every cell](evidence/f1_f2_b200_retests.md) |
| F3 attribution | **Modelled.** Shapley shares allocate predicted excess latency among tenants under the simulator's assumptions. The method can flag non-load causes and low-confidence rankings. [Attribution method](f3_blame.md) |
| F3 known-answer check | **INCONCLUSIVE.** The synthetic, MODELED CSE flood produced zero TTFT SLO excess, so F3 had nothing to apportion. Synthetic sanity check passed; F3's split is close to load-share blame, so this test does not show F3 adds anything beyond request counting. [CPU mock evidence](evidence/f3_known_answer.md) |
| F3 known-answer on B200 curves | **FAIL.** Preregistered check on the historical B200 mechanism and the fairness flood arrivals: F3 blamed AIML more than CSE at the two smaller floods, and the largest-flood ranking was unstable, although capping CSE cut AIML p95 by [39.6%](evidence/dgx_fairness_distinct.md) to [75.2%](evidence/dgx_fairness_distinct.md) on the real B200. Symmetric targets reverse the ranking. [Preregistration](evidence/f3_b200_known_answer_prereg.md) · [Result](evidence/f3_b200_known_answer.md) |
| F3 interference matrix on the B200 | **v1 FAIL, v2 PASS (both preregistered, scored once).** v1 did not model the server's sequence cap: at the heavy flood the modeled AIML rise from CSE was [4.48 s](evidence/f3_interference_result.md) against [15.09 s](evidence/f3_interference_result.md) measured, a ratio of [0.297](evidence/f3_interference_result.md). v2 models the cap and was tested on new floods: CSE was the top aggressor for AIML and OPS in both measured and modeled results, and the modeled over measured AIML rise was [0.627](evidence/f3_interference_v2_result.md) and [0.840](evidence/f3_interference_v2_result.md), inside the preregistered band. The model under-predicts the harm, and light-load solo TTFT is still over-predicted. One GPU, one model, one vLLM configuration. [v2 preregistration](evidence/f3_interference_v2_prereg.md) · [Result](evidence/f3_interference_v2_result.md) |
| F4 forecasting | **Negative result.** On onset-only test origins, ROC-AUC was [0.5000](f4_v2_results.md) for every group except ChatGPT-API, and [0.5455](f4_v2_results.md) for ChatGPT-API. No validation alarm rule was found for any group. The onset labels used formula-generated TTFT on chronological FIT data. [Forecast evidence](f4_v2_results.md) |

### Built since then, waiting for the GPU

Everything here is **SIMULATED or scored on data that was seen while building**. None of it is a DGX pass. The tests are written down before their runs, and [their order](dgx_day.md) is fixed.

| Part | What is known | Next test |
|---|---|---|
| [Engine simulator](engine_sim.md) and F1 v2 | Median TTFT p95 error of [3.8%](evidence/engine_sim_prereg.md) on [65](evidence/engine_sim_prereg.md) measured cells, against [22.4%](evidence/engine_sim_prereg.md) for F1 v1. The cells were seen while it was built. | [J7 and J8](evidence/engine_sim_prereg.md) |
| F2 v4 | Uses the simulator and may answer BORDERLINE. | [J7](evidence/f2_v4_prereg.md), [J8](evidence/f2_rate_prereg.md), [J9](evidence/f2_new_shapes_prereg.md) |
| F3 v4 | Named the right team in [48](evidence/f3_v4_fairness_check.md) of [54](evidence/f3_v4_fairness_check.md) old B200 trials. Its constants came from the same logs. | [J6](evidence/f3_v4_prereg.md) |
| F4 v3 | **FAIL in all three blind tests** on new simulated traffic. Do not page anyone with it. [Result](f4_v3.md) | [J3](f4_j3_plan.md) |
| Fair queueing between teams | Off by default. Helps a quiet team in the simulation. [Limits](fair_queue.md) | Not planned yet |
| F4 v4 | Flags on arrival a request that will be late, seconds ahead. The Gateway setting is off by default. [Rule](f4_v4.md), [setting](f4_after_the_gpu_tests.md) | [J6](f4_v4.md) |
| F4 v5 | v3 without the false alarm after a stall, no earlier warnings. SIMULATED only. The late warning can learn real token counts, off by default. F4 v6 also repairs a timing bug of the live rule. [Rules](f4_v5.md) | [Second round](evidence/f4_round2_prereg.md), and the runs of v3 and v4, [pass marks](f4_v5.md#pass-marks) |

## Limits

- The gateway and incident drills used a CPU mock. Fairness evidence includes separate CPU mock and measured Kaggle T4 runs. The Kaggle form check also used measured T4 inputs. The historical B200 sweep is separate evidence used for model fitting. The only new B200 serving runs are the fairness launches, whose raw archives are committed.
- The shared GPU stayed occupied by another user's process ([14820](evidence/gpu_access.md) to [47878](evidence/gpu_access.md) MiB in use), so the idle-gated watcher was refused [169](evidence/gpu_access.md) times by mid-afternoon of the first day and then exited without launching. The gate was never weakened. [GPU access record](evidence/gpu_access.md)
- The sealed BurstGPT held-out partition was never used. [Split and scoring protocol](f4_v2_results.md)

For updates, make each numeric claim the text of an inline link to its committed evidence. Run `python scripts/check_results_numbers.py` after committing the cited evidence. The dashboard links count its JSON entries, and the lock link rounds the stored APE fraction to the displayed percentage.
