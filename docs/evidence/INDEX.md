# Submission evidence index

Each entry maps a claim in [RESULTS.md](../RESULTS.md) to the underlying evidence. MEASURED describes observed data, including timings from mock workloads. SYNTHETIC describes fixture inputs or demonstrations. MODELED describes inferred outputs.

| Claim in the submission | Evidence | Label | Evidence boundary |
|---|---|---|---|
| Fleet dashboard panel and row inventory, status strip, host, accelerator, serving, alerts, incident, governance and log views | [Dashboard JSON](../../monitoring/demo/dashboards/fleet.json) | SYNTHETIC | Layout and queries do not establish live availability on every source. |
| Fleet trend projections, SLO lines and disconnected-source display | [Fleet generator](../../monitoring/dashboards/build_fleet.py) | MODELED | Trend projections do not establish real exhaustion lead time. |
| DGX host and read-only accelerator telemetry, observed shared-card activity and remote-write sample delivery | [Telemetry record](real_telemetry.md) | MEASURED | The operator excerpt does not contain a full scrape history or a serving benchmark. |
| Grafana Cloud export and offline predictive rule replay procedure | [Export runbook](grafana_export_runbook.md) | MEASURED input and MODELED replay when run | The runbook is a procedure. It supplies no completed Cloud replay results. |
| Ops Console combines status, fleet, serving, twin, alerts and tenant views with source labels | [Console](../console.md) | SYNTHETIC | A local demonstration does not establish coverage for every live source. |
| Gateway tracing, trace-context forwarding, first-token event and verified local OTLP export | [Tracing](../tracing.md) · [Export verification](submission_checks.md) | MEASURED | Export verification uses a local receiver and CPU mock. |
| NVML resource and health metrics, node exporter and mock serving scrapes | [Exporter](../../exporter/nvml_exporter.py) · [Demo scrape configuration](../../monitoring/demo/prometheus.yml) | SYNTHETIC | The laptop Compose demonstration supplies no physical accelerator metrics. |
| Predictive rule guards and disk, memory, cache and request-queue lead-time examples | [Promtool protocol and results](../proactive_ops.md) | SYNTHETIC | Lead times are from generated test series. |
| Predictive replay of exported DGX host and NVML telemetry | [Replay record](predictive_real.md) · [Export procedure](grafana_export_runbook.md) | MODELED on MEASURED input | INCONCLUSIVE. No alerts fired, and the absent vLLM scrape leaves the KV rule unverified. No lead time established. |
| CI rejected the risky proposal when the predicted upper bound exceeded the configured SLO | [Gate reproduction and CI record](submission_checks.md) · [Pre-flight gate](../f2_preflight.md) | MODELED | The predicted bound is not a serving latency reading. |
| Acknowledge, assign, escalate, resolve, postmortem and incident metrics | [Incident lifecycle](../incident_lifecycle.md) · [Notifier code](../../incidents/notify.py) | SYNTHETIC | Implementation and tests do not establish incident response times in production. |
| Drill scrape cadence, hold periods, production timeout and reported timing definitions | [Drill protocol](drills.md) | MEASURED | These timings apply to the controlled CPU mock run. |
| Backend-down condition, notification and resolution | [Drill table](drills.md) · [Raw incidents](drills.json) | MEASURED | CPU mock fault. |
| Upstream-error condition, notification and resolution | [Drill table](drills.md) · [Raw incidents](drills.json) | MEASURED | CPU mock fault. |
| Hang condition, notification and resolution | [Drill table](drills.md) · [Raw incidents](drills.json) | MEASURED | CPU mock fault. |
| Latency condition, notification and resolution | [Drill table](drills.md) · [Raw incidents](drills.json) | MEASURED | Drill rule and CPU mock fault. |
| Tenant-flood condition, notification and resolution | [Drill table](drills.md) · [Raw incidents](drills.json) | MEASURED | Drill rule and CPU mock fault. |
| Exporter-down condition, notification and resolution | [Drill table](drills.md) · [Raw incidents](drills.json) | MEASURED | Drill rule and exporter fixture. |
| Original hang miss, observed gateway timeouts, availability-rule fix and successful re-drill | [Drill history](drills.md) · [Production availability rules](../../monitoring/rules/availability.yml) | MEASURED | The post-fix result is controlled fault-injection evidence. |
| Daily token budget, retry guidance on rejection and cap without priority scheduling | [Gateway accounting](../tenant_quotas.md) · [Fairness method](fairness.md) | SYNTHETIC | The gateway behavior was exercised with mock traffic. |
| Protected-tenant percentiles, success and served share, flooding-tenant rejections and served share | [Fairness repeats](fairness.md) | MEASURED | Results apply to the tested CPU mock workload and cap. |
| Real-vLLM T4 admission control: lower protected-tenant TTFT and higher inter-token and end-to-end latencies | [Real-engine fairness evidence](t4_fairness.md) | MEASURED | One T4 session with tiny requests. Model throughput and B200 behavior remain unverified. |
| DGX B200 admission control: lower protected-tenant TTFT, inter-token and end-to-end latency, with most flooding-tenant requests rejected | [DGX fairness evidence](dgx_fairness.md) | MEASURED | One session, floods 100 and 150 only, idle GPU before and after the run. |
| Tenant request, token and rejection aggregates | [Usage report](usage.md) | MEASURED | The counts cover the mock experiment arms. |
| Locked response-curve candidate and historical inner TTFT selection error | [Fit report](../f1_fit_report.md) · [Lock](../../configs/f1_deployment_lock.json) | MODELED | The inner selection error is not independent confirmation. |
| Kaggle T4 serving sweep | [Sweep provenance and excerpts](t4_sweep/README.md) | MEASURED | Closed-loop points on T4 with the Kaggle model. No KV-saturated points. |
| KV-capped Kaggle T4 sweep: refit error beyond KV capacity and breach calls | [KV-capped sweep and refit](t4_kvpressure/README.md) | MODELED on MEASURED input | One T4 session with the cache forced to 1,024 blocks. The median TTFT p95 error was 97.85% (FAIL); breach calls at the 3 s SLO caught 11, missed 0, 3 false alarms. Report with the unsaturated 7.60% result. |
| Predictive KV-saturation rule replayed on real vLLM `/metrics` | [T4 KV scrape replay](t4_kv_scrape.md) | MODELED on MEASURED input | One T4 ramp with a forced KV cap: 2 firings, 1 confirmed (90 s lead), 0 false alarms, 1 unknown. One observation, not a rate. Raw archive pending. |
| Kaggle T4 response-curve refit and leave-one-shape-out form check | [Validation](t4_validation.md) · [Sweep provenance](t4_sweep/README.md) | MODELED on MEASURED input | The refit covers the Kaggle hardware and tested shapes, without KV saturation or evidence of B200 accuracy. |
| Pre-flight verdicts, audit, CI failure rules and Console what-if | [Gate policy](../f2_preflight.md) · [Console](../console.md) | MODELED | The advisory decision depends on model coverage and validation state. |
| Held-out-shape backtest missed-breach and false-alarm counts, and lack of PASS decisions | [Backtest](f2_backtest.md) · [Raw backtest](f2_backtest.json) | MODELED | Held-out shapes are from the historical sweep, distinct from the sealed trace partition. |
| Kaggle T4 held-out-shape breach backtest | [Breach backtest](t4_backtest.md) · [Refit predictions](t4_validation.json) | MODELED versus MEASURED | T4 refit on the same sweep cohort with shapes held out. B200 false alarms remain open. |
| Attribution shares, sensitivity and non-load-cause handling | [Attribution](../f3_blame.md) | MODELED | Shapley shares depend on the simulator's counterfactuals. |
| Forecast ROC-AUC, validation alarm finding and onset-only scoring protocol | [Evaluation](../f4_v2_results.md) | MODELED | Formula-generated TTFT is not measured serving latency. |
| Submission serving experiments are CPU mock measurements and the historical B200 sweep is separate | [Results limits](../RESULTS.md#limits) · [Historical fit](../f1_fit_report.md) | MEASURED | The submission cites no completed new measured B200 serving run. |
| Shared-GPU occupancy, repeated refusals and queue launcher behavior in the dated access record | [GPU access record](gpu_access.md) | MEASURED | Observations are limited to the documented session. |
| Forecast evaluation used FIT and kept the final BurstGPT holdout sealed | [Forecast split protocol](../f4_v2_results.md) | MODELED | The recorded protocol covers the reported evaluation. |
