# Track Five submission results

The platform combines serving observability, proactive operations, incident management, and tenant governance. The causal twin supports predictions and counterfactual analysis. The evidence below distinguishes CPU measurements, synthetic tests, and estimates derived from a historical sweep.

## Unified observability

- The Fleet Grafana dashboard has [20 panels](../monitoring/demo/dashboards/fleet.json#panel-count) across [5 rows](../monitoring/demo/dashboards/fleet.json#row-count). It covers hosts, the GPU tier, serving SLOs, proactive alerts and incidents, and tenant governance.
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

The F2 CI gate failed the [deliberately risky proposal](https://github.com/Benzene071106/internship-/pull/73). Its modeled upper bound was [5.054 s](evidence/submission_checks.md) against the [3.0 s](../configs/slos.yaml) TTFT p95 SLO. [Reproduction and CI run](evidence/submission_checks.md) · [Gate policy](f2_preflight.md)

## Incident management

Operators can acknowledge, assign and resolve incidents. Unacknowledged incidents escalate. Resolution writes a factual timeline to a Markdown postmortem. The notifier exports MTTA, MTTR and open-incident metrics. [Incident lifecycle](../incidents/notify.py)

**Mock backend, CPU.** Prometheus scraped and evaluated every [15 s](evidence/drills.md). The latency and hang scenarios used GatewayTTFTBurn with [60 s and 30 s windows](evidence/drills.md). MTTD runs from injection to firing, time to notify from firing to the file notification, and MTTR from injection to resolution.

| Fault | Result | MTTD (s) | Notify (s) | MTTR (s) |
|---|---|---:|---:|---:|
| Backend down | FIRED | [38.363](evidence/drills.md) | [0.012](evidence/drills.md) | [98.389](evidence/drills.md) |
| Latency | FIRED | [28.537](evidence/drills.md) | [0.008](evidence/drills.md) | [43.545](evidence/drills.md) |
| Upstream errors | FIRED | [33.112](evidence/drills.md) | [0.008](evidence/drills.md) | [93.133](evidence/drills.md) |
| Hang | MISSED | — | — | — |
| Tenant flood | FIRED | [6.664](evidence/drills.md) | [0.007](evidence/drills.md) | [21.673](evidence/drills.md) |
| Exporter down | FIRED | [17.429](evidence/drills.md) | [0.013](evidence/drills.md) | [32.436](evidence/drills.md) |

The first real-signal drill missed the hang after [65 s](evidence/drills.md). A request that times out can leave the TTFT histogram without successful samples. That gap prompted the follow-up `availability.yml` rules. The availability-rule revision and re-drill measurements are pending committed evidence. [Original drill record](evidence/drills.json)

## Resource governance

The gateway enforces a daily token budget per group. Exhausted budgets return [HTTP 429](../gateway/app.py) with `Retry-After`. The fairness experiment used a separate CSE inflight cap derived from the burst-cap policy. The gateway has no priority scheduler. [Gateway implementation](../gateway/app.py) · [Fairness method](evidence/fairness.md)

**Mock backend, CPU.** The table shows repeat medians through the real gateway. Demand-normalised share is successful completions divided by offered requests.

| Metric | Baseline | Burst cap |
|---|---:|---:|
| Protected AIML p50 latency (ms) | [481.608](evidence/fairness.md) | [123.203](evidence/fairness.md) |
| Protected AIML p95 latency (ms) | [818.527](evidence/fairness.md) | [132.826](evidence/fairness.md) |
| Protected AIML p99 latency (ms) | [874.542](evidence/fairness.md) | [138.584](evidence/fairness.md) |
| Protected AIML success / served-to-offered | [1.000](evidence/fairness.md) | [1.000](evidence/fairness.md) |
| Flooding CSE rejections | [0](evidence/fairness.md) | [342](evidence/fairness.md) |
| Flooding CSE served-to-offered | [1.000](evidence/fairness.md) | [0.430](evidence/fairness.md) |

The daily usage export aggregates requests, tokens and rejections by tenant across both experiment arms. [Committed mock usage report](evidence/usage.md)

## Twin features

| Feature | Result |
|---|---|
| F1 response curves | **CANDIDATE.** The locked chunk-log-queue model had [35.7%](../configs/f1_deployment_lock.json#inner_median_ape_percent) inner median TTFT p95 APE on the historical B200 sweep. This is an inner selection statistic. Clean independent confirmation remains open. [Gate state](../configs/f1_gate_state.json) · [Confirmation protocol](f1_clean_confirmation_protocol.md) |
| F2 pre-flight | **PASS**, **RISKY**, **BLOCK**, or **UNKNOWN**, with reasons and an audit record. CI fails RISKY and BLOCK. A CANDIDATE validation gate can leave a verdict UNKNOWN. [Verdict definitions](f2_preflight.md) |
| F3 attribution | **Modelled.** Shapley shares allocate predicted excess latency among tenants under the simulator's assumptions. The method can flag non-load causes and low-confidence rankings. [Attribution method](f3_blame.md) |
| F4 forecasting | **Negative result.** On onset-only test origins, ROC-AUC was [0.5000](f4_v2_results.md) for every group except ChatGPT-API, and [0.5455](f4_v2_results.md) for ChatGPT-API. No validation alarm rule was found for any group. The onset labels used formula-generated TTFT on chronological FIT data. [Forecast evidence](f4_v2_results.md) |

## Limits

- Serving experiments in this submission used a mock backend on CPU. The historical B200 sweep is separate evidence used for model fitting. The submission has no new measured B200 serving run.
- The operator reported that the shared GPU remained occupied and the idle-gated watcher stopped without launching. The watcher timestamps are pending a committed operator log.
- The sealed BurstGPT held-out partition was never used. [Split and scoring protocol](f4_v2_results.md)

For updates, make each numeric claim the text of an inline link to its committed evidence. Run `python scripts/check_results_numbers.py` after committing the cited evidence. The dashboard links count its JSON entries, and the lock link rounds the stored APE fraction to the displayed percentage.
